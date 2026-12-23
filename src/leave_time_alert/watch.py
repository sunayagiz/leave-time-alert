"""Watch the calendar and send the "leave now" alert. Call tick() once a minute.

What is sent stands in a small file, so a restart does not repeat it. The file and the log
hold no title, address or stop. After a restart the way already announced is no longer known,
so a cancellation after that point is not reported for it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from leave_time_alert.rules import (
    ARRIVE_EARLY, WARN_AHEAD, Destination, Event, HomeStop, alert_text, at_night, destination_of, first_check,
    leave_at, next_check, reroute_text, short_title,
)
from leave_time_alert.transit import Journey, TransitError, TransitService, choose, problem

log = logging.getLogger(__name__)

CALENDAR_EVERY = timedelta(minutes=15)
CALENDAR_SILENT = timedelta(hours=1)
RETRY = timedelta(minutes=2)
TRIES = 3
SLOW_RETRY = timedelta(minutes=30)  # after three failures, while there is still time
GIVE_UP = timedelta(hours=2)  # before the start: without any connection by then, the user is told
FOLLOW_EVERY = timedelta(minutes=5)  # after the alert
NEAR = timedelta(minutes=15)  # on foot from the home stop: no train is looked for
LOOK_AHEAD_DAYS = 1
KEEP_SENT_DAYS = 3


class CalendarUnavailable(Exception):
    """Raised by the calling program's calendar function when the calendar does not answer."""


@dataclass
class Trip:
    key: str  # changes with the start or the place, so a moved appointment begins anew
    title: str
    place: str
    start: datetime
    destination: Destination
    next_look: datetime
    way: Journey | None = None
    seen_at: datetime | None = None  # when `way` was last confirmed
    failures: int = 0
    stage: str = "waiting"  # waiting, following (alert is out), done


class LeaveWatcher:
    def __init__(self, calendar: Callable[[date, date], list[Event]], transit: TransitService,
                 send: Callable[[str], object], home: HomeStop, zone: ZoneInfo, state_file: Path) -> None:
        self._calendar, self._transit, self._send = calendar, transit, send
        self.home = home  # may be replaced while running: the service can give a stop a new id
        self._zone, self._state_file = zone, state_file
        self._trips: dict[str, Trip] = {}
        self._positions: dict[str, tuple[float, float]] = {}  # looked-up addresses, in memory only
        self._next_read: datetime | None = None
        self._silent_since: datetime | None = None
        self._sent, self._muted_day, self._calendar_told = self._load()

    # ----- called from outside ---------------------------------------------------------

    def tick(self, now: datetime | None = None) -> None:
        """Raises only when `send` does; the message is then due again."""
        now = now or datetime.now(timezone.utc)
        if self.muted(now):
            return
        if self._next_read is None or (now >= self._next_read and not at_night(now, self._zone)):
            self._read_calendar(now)
        for trip in list(self._trips.values()):
            if trip.stage == "waiting":
                self._before_alert(trip, now)
            elif trip.stage == "following":
                self._after_alert(trip, now)

    def mute(self, now: datetime, on: bool = True) -> None:
        """The user is not at home: no alerts and no questions for the rest of this day."""
        self._muted_day = self._day(now) if on else ""
        self._save(now)

    def muted(self, now: datetime) -> bool:
        return self._muted_day == self._day(now)

    # ----- calendar ----------------------------------------------------------------------

    def _read_calendar(self, now: datetime) -> None:
        today = now.astimezone(self._zone).date()
        self._next_read = now + CALENDAR_EVERY
        try:
            events = self._calendar(today, today + timedelta(days=LOOK_AHEAD_DAYS))
        except CalendarUnavailable as exc:
            log.warning("Calendar not read: %s", exc)
            self._silent_since = self._silent_since or now
            if now - self._silent_since >= CALENDAR_SILENT and self._calendar_told != self._day(now):
                self._send("⚠️ Bir saattir takvime bakamıyorum, çıkış uyarısı gelmeyebilir.")
                self._calendar_told = self._day(now)
                self._save(now)
            return
        self._silent_since = None
        found = {trip.key: trip for trip in map(self._trip, events) if trip and trip.start > now}
        self._trips = {key: self._trips.get(key, trip) for key, trip in found.items()}

    def _trip(self, event: Event) -> Trip | None:
        destination = destination_of(event)
        if destination is None or event.start is None:
            return None
        start = event.start.astimezone(timezone.utc)
        named = f"{event.id}|{start.isoformat()}|{destination}"
        key = hashlib.sha256(named.encode()).hexdigest()[:16]
        return Trip(key, short_title(event.title), destination.text or " ".join(event.place.split()), start, destination,
                    next_look=first_check(start, self._zone), stage="done" if key in self._sent else "waiting")

    # ----- before the alert -----------------------------------------------------------------

    def _before_alert(self, trip: Trip, now: datetime) -> None:
        if now >= trip.start:
            trip.stage = "done"
            return
        if now >= trip.next_look:
            self._look(trip, now)
        if trip.stage == "waiting" and trip.way is not None and now >= leave_at(trip.way, self.home) - WARN_AHEAD:
            retrying = trip.failures and trip.failures < TRIES and now < leave_at(trip.way, self.home)
            if retrying:
                return
            stale = trip.seen_at if trip.failures else None
            self._send(alert_text(trip.title, trip.start, trip.place, trip.way, self.home, now, self._zone, stale))
            self._mark_sent(trip, now)
            trip.stage, trip.failures, trip.next_look = "following", 0, now + FOLLOW_EVERY

    def _look(self, trip: Trip, now: datetime) -> None:
        if not trip.destination.known:
            self._give_up(trip, now, "Adres yarım, sokak ve şehir birlikte lazım")
            return
        try:
            position = self._position(trip.destination)
            if position is None:
                self._give_up(trip, now, f"Adresi haritada bulamadım: {trip.place}")
                return
            arrive_by = trip.start - ARRIVE_EARLY
            ways = self._transit.plan(self.home.id, position, arrive_by=arrive_by)
        except TransitError as exc:
            self._look_failed(trip, now, exc)
            return
        trip.failures = 0
        on_foot = min((way.walking for way in ways if not way.rides), default=None)
        if on_foot is not None and on_foot <= NEAR:
            minutes = round(on_foot.total_seconds() / 60)
            self._give_up(trip, now, f"Varış yeri ev durağından {minutes} dk yürüme mesafesinde")
            return
        way = choose(ways, arrive_by)
        if way is None:
            self._give_up(trip, now, "Toplu taşıma bağlantısı bulamadım")
            return
        trip.way, trip.seen_at = way, now
        trip.next_look = next_check(now, leave_at(way, self.home)) or trip.start

    def _look_failed(self, trip: Trip, now: datetime, exc: TransitError) -> None:
        trip.failures += 1
        log.warning("Connection look failed (%d in a row): %s", trip.failures, exc)
        if trip.failures < TRIES:
            trip.next_look = now + RETRY
        elif trip.way is not None:
            trip.next_look = next_check(now, leave_at(trip.way, self.home)) or trip.start
        elif now >= trip.start - GIVE_UP:
            self._give_up(trip, now, "Bağlantılara bakamadım")
        else:
            trip.next_look = min(now + SLOW_RETRY, trip.start - GIVE_UP)

    def _position(self, destination: Destination) -> tuple[float, float] | None:
        if destination.position is not None:
            return destination.position
        if destination.text not in self._positions:
            found = self._transit.locate(destination.text)
            if found is None:
                return None
            self._positions[destination.text] = found
        return self._positions[destination.text]

    def _give_up(self, trip: Trip, now: datetime, why: str) -> None:
        clock = f"{trip.start.astimezone(self._zone):%H:%M}"
        self._send(f"⚠️ {why}. {trip.title} {clock}, yola kendin bak.")
        self._mark_sent(trip, now)
        trip.stage = "done"

    # ----- after the alert: cancelled trains and missed changes, one new way ------------------

    def _after_alert(self, trip: Trip, now: datetime) -> None:
        assert trip.way is not None
        if now >= trip.way.rides[-1].start:
            trip.stage = "done"
            return
        if now < trip.next_look:
            return
        trip.next_look = now + FOLLOW_EVERY
        try:
            trip.way = self._transit.refresh(trip.way)
            trouble = problem(trip.way, now)
            if trouble is None:
                trip.failures = 0
                return
            position = self._position(trip.destination)
            assert position is not None  # it was found for the alert
            from_home = trouble.stop_id == trip.way.rides[0].from_id
            if from_home:  # not on the first vehicle yet
                walk = self.home.walk if now < leave_at(trip.way, self.home) else timedelta()
                ways = self._transit.plan(self.home.id, position, depart_at=now + walk)
            else:
                ways = self._transit.plan(trouble.stop_id, position, depart_at=max(now, trouble.ready_at))
        except TransitError as exc:
            trip.failures += 1
            log.warning("Look after the alert failed (%d in a row): %s", trip.failures, exc)
            if trip.failures == TRIES:
                self._send(f"⚠️ Gecikme ve iptalleri artık göremiyorum, yolda kendin bak. {trip.title}.")
                trip.stage = "done"
            return
        # Earliest arrival: a limit in the past makes choose() fall back to it.
        self._send(reroute_text(trip.title, trip.start, trouble, choose(ways, now), self._zone))
        trip.stage = "done"

    # ----- what was sent --------------------------------------------------------------------------

    def _day(self, now: datetime) -> str:
        return now.astimezone(self._zone).date().isoformat()

    def _mark_sent(self, trip: Trip, now: datetime) -> None:
        self._sent[trip.key] = self._day(now)
        self._save(now)

    def _load(self) -> tuple[dict[str, str], str, str]:
        try:
            saved = json.loads(self._state_file.read_text(encoding="utf-8"))
            return dict(saved["sent"]), str(saved["muted_day"]), str(saved["calendar_told"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("The list of sent leave alerts could not be read: %s", type(exc).__name__)
        return {}, "", ""

    def _save(self, now: datetime) -> None:
        oldest = (now.astimezone(self._zone).date() - timedelta(days=KEEP_SENT_DAYS)).isoformat()
        self._sent = {key: day for key, day in self._sent.items() if day >= oldest}
        content = {"sent": self._sent, "muted_day": self._muted_day, "calendar_told": self._calendar_told}
        part = self._state_file.with_suffix(".tmp")
        part.write_text(json.dumps(content), encoding="utf-8")
        os.replace(part, self._state_file)
