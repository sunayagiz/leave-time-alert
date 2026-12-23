"""A stand-in for the journey service: answers from a list and keeps every question it was asked."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from leave_time_alert.transit import Journey, TransitError


class FakeTransit:
    def __init__(self) -> None:
        self.asked: list[tuple] = []
        self.position: tuple[float, float] | None = (52.1, 10.1)
        self.answer: Callable[..., list[Journey]] = lambda **_: []
        self.now_like: Callable[[Journey], Journey] = lambda journey: journey
        self.down = False

    def _note(self, *question) -> None:
        self.asked.append(question)
        if self.down:
            raise TransitError("no answer")

    def locate(self, address: str) -> tuple[float, float] | None:
        self._note("locate", address)
        return self.position

    def plan(self, from_stop: str, to: tuple[float, float], *, arrive_by: datetime | None = None,
             depart_at: datetime | None = None) -> list[Journey]:
        self._note("plan", from_stop, to, arrive_by, depart_at)
        return self.answer(from_stop=from_stop, arrive_by=arrive_by, depart_at=depart_at)

    def refresh(self, journey: Journey) -> Journey:
        self._note("refresh", journey.id)
        return self.now_like(journey)

    def count(self, kind: str) -> int:
        return sum(question[0] == kind for question in self.asked)
