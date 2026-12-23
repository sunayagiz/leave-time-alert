"""One way by public transport, and the rules that judge it: does it hold, and which one is best.

No network here. A real service (transitous.py) and the fake one of the tests
both answer with these types. All times are in UTC: Python subtracts two local times
by the hands of the clock, which is an hour wrong in the night of a clock change.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol


class TransitError(Exception):
    """The service did not answer. The text names neither an address nor a stop."""


@dataclass(frozen=True)
class Leg:
    """One vehicle, or one walk (then `line` is empty)."""

    line: str
    from_stop: str
    to_stop: str
    planned_start: datetime
    start: datetime  # with the delay known now
    planned_end: datetime
    end: datetime
    direction: str = ""
    platform: str = ""
    from_id: str = ""
    to_id: str = ""
    cancelled: bool = False
    live: bool = False  # False: the times are the timetable, nobody reported the vehicle

    @property
    def delay_minutes(self) -> int:
        return round((self.start - self.planned_start).total_seconds() / 60)


@dataclass(frozen=True)
class Journey:
    legs: tuple[Leg, ...]
    id: str = ""  # what the service calls it, to ask for the same way again

    @property
    def rides(self) -> tuple[Leg, ...]:
        return tuple(leg for leg in self.legs if leg.line)

    @property
    def changes(self) -> int:
        return len(self.rides) - 1

    @property
    def walking(self) -> timedelta:
        return _walks(self.legs)

    @property
    def arrival(self) -> datetime:
        """With today's delays: the end of the last vehicle and the walk after it."""
        last = self.rides[-1]
        return last.end + _walks(self.legs[self.legs.index(last) + 1:])

    @property
    def be_at_first_stop(self) -> datetime:
        """The timetable counts, not the delay: a late train can catch up. An early one is believed."""
        first = self.rides[0]
        return min(first.planned_start, first.start) - _walks(self.legs[:self.legs.index(first)])


@dataclass(frozen=True)
class Problem:
    leg: Leg  # the vehicle that cannot be taken
    stop_id: str  # where the traveller is then
    ready_at: datetime  # and from when


class Cancelled(Problem):
    pass


class MissedConnection(Problem):
    pass


class TransitService(Protocol):
    def find_stop(self, name: str) -> tuple[str, str] | None:
        """The id of a stop and its full name, or None when no stop fits the name."""

    def locate(self, address: str) -> tuple[float, float] | None:
        """The position of an address, or None when it is not found down to the street."""

    def plan(self, from_stop: str, to: tuple[float, float], *, arrive_by: datetime | None = None,
             depart_at: datetime | None = None) -> list[Journey]:
        """Connections; also the way on foot, as a journey without a ride, when it is short."""

    def refresh(self, journey: Journey) -> Journey:
        """The same way with the delays and cancellations of this moment."""


def _walks(legs: Iterable[Leg]) -> timedelta:
    return sum((leg.end - leg.start for leg in legs if not leg.line), timedelta())


def problem(journey: Journey, now: datetime) -> Problem | None:
    """The first vehicle still ahead that is cancelled or cannot be reached."""
    before: Leg | None = None
    for leg in journey.rides:
        if leg.start < now and not leg.cancelled:  # already left, with the traveller or without
            before = leg
            continue
        if leg.cancelled and leg.end >= now:
            if before is None:
                return Cancelled(leg, leg.from_id, leg.planned_start)
            return Cancelled(leg, before.to_id, before.end)
        if before is not None:
            between = journey.legs[journey.legs.index(before) + 1:journey.legs.index(leg)]
            if before.end + _walks(between) > leg.start:
                return MissedConnection(leg, before.to_id, before.end)
        before = leg
    return None


def choose(journeys: Iterable[Journey], arrive_by: datetime) -> Journey | None:
    """The latest start that arrives in time and holds; if none does, the earliest arrival."""
    usable = [j for j in journeys if j.rides and problem(j, j.be_at_first_stop) is None]
    in_time = [j for j in usable if j.arrival <= arrive_by]
    if in_time:
        return max(in_time, key=lambda j: (j.be_at_first_stop, -j.changes))
    return min(usable, key=lambda j: j.arrival, default=None)
