"""The rules of the "leave now" alert: which appointments count, when to look, and the message.

Title, place and notes of an appointment can come from other people. They are only compared
and printed here. Of the place, nothing but the address part is handed on to a service.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from leave_time_alert.transit import Cancelled, Journey, Leg, Problem

ARRIVE_EARLY = timedelta(minutes=10)  # be there this long before the start
RESERVE = timedelta(minutes=3)  # stand at the stop this long before the vehicle leaves
WARN_AHEAD = timedelta(minutes=10)  # the alert goes out this long before leaving
LOOKS_BEFORE_LEAVING = (timedelta(minutes=60), timedelta(minutes=30), timedelta(minutes=15))
FIRST_LOOK = timedelta(hours=12)  # before the start
NIGHT_START, NIGHT_END, LAST_EVENING_LOOK = time(23, 0), time(7, 0), time(22, 45)
TITLE_LENGTH = 80


@dataclass(frozen=True)
class Event:
    """One appointment, as the calendar of the calling program hands it over."""

    id: str  # the same for one appointment as long as it exists; repeats need one each
    title: str
    start: datetime | None  # with a time zone; None for an all-day event
    place: str = ""  # with its line breaks: a name often stands on another line than the street
    notes: str = ""
    cancelled: bool = False
    position: tuple[float, float] | None = None  # latitude, longitude, when the calendar has them


@dataclass(frozen=True)
class HomeStop:
    """The stop near home, as the user named it, and the walk to it. The home address is not known here."""

    id: str
    name: str
    walk: timedelta


# ----- which appointments ------------------------------------------------------------


@dataclass(frozen=True)
class Destination:
    """What may leave the machine: a position, or the address part of the place. Neither: unclear."""

    position: tuple[float, float] | None = None
    text: str = ""

    @property
    def known(self) -> bool:
        return self.position is not None or bool(self.text)


_LINK = re.compile(r"https?://|www\.", re.I)
_ONLINE = re.compile(r"\b(online|çevrim ?içi|uzaktan|zoom|teams|google meet|webex|skype|video ?call)\b", re.I)
_CALL_LINK = re.compile(r"https?://\S*(zoom\.us|teams\.microsoft|teams\.live|meet\.google|webex\.com)", re.I)

_W = r"[A-Za-zÄÖÜäöüßéè\-]"
_KIND = r"(?:stra(?:ß|ss)e|str\.|weg|platz|allee|gasse|ring|damm|ufer|markt|steig|chaussee|promenade)"
_STREET = re.compile(
    rf"(?:(?:Am|An|Auf|Im|In|Zum|Zur|Unter|der|den|dem|Alte[rnm]?|Neue[rnm]?|Große[rnm]?|Kleine[rnm]?)\s+)*"
    rf"(?:{_W}+{_KIND}|{_W}+\s+{_KIND}|{_KIND})\s*\d+\s?[a-z]?(?:\s?-\s?\d+)?\b", re.I)
_TOWN = re.compile(rf"(?:D-?\s?)?(?:\d{{5}}\s+)?[A-ZÄÖÜ]{_W}+(?:[ /](?:{_W}+|\({_W}+\))){{0,3}}")
_POSTCODE_TOWN = re.compile(rf"\b\d{{5}}\s+[A-ZÄÖÜ]{_W}+")
_STATION = re.compile(rf"(?:{_W}+\s+){{1,3}}(?:Hbf|Hauptbahnhof|Bahnhof|Bf|Flughafen)\b|\bFlughafen\s+{_W}+", re.I)
_BARE_STATION = re.compile(r"\b(Hbf|Hauptbahnhof|Bahnhof)\b", re.I)


def destination_of(event: Event) -> Destination | None:
    """Where to go. None: no alert for this one. An unknown Destination: half an address, ask."""
    if event.start is None or event.cancelled:
        return None
    place = event.place
    if _LINK.search(place) or _ONLINE.search(f"{event.title} {place}") or _CALL_LINK.search(event.notes):
        return None
    if event.position is not None:
        return Destination(position=event.position)
    return _address_in(place)


def _address_in(place: str) -> Destination | None:
    parts = [part.strip() for part in re.split(r"[,\n;]", place) if part.strip()]
    for index, part in enumerate(parts):
        street = _STREET.search(part)
        if street is None:
            continue
        town = next((p for p in (part[street.end():].strip(), *parts[index + 1:index + 2]) if _TOWN.fullmatch(p)), "")
        return Destination(text=f"{street.group().strip()}, {town}") if town else Destination()
    for part in parts:
        if station := _STATION.search(part):
            return Destination(text=station.group().strip())
    if _POSTCODE_TOWN.search(place) or _BARE_STATION.search(place):
        return Destination()
    return None


# ----- when -----------------------------------------------------------------------------


def at_night(moment: datetime, zone: ZoneInfo) -> bool:
    clock = moment.astimezone(zone).time()
    return clock >= NIGHT_START or clock < NIGHT_END


def first_check(start: datetime, zone: ZoneInfo) -> datetime:
    """Twelve hours before the start. In the night it is moved to the evening before it."""
    moment = start - FIRST_LOOK
    if not at_night(moment, zone):
        return moment
    local = moment.astimezone(zone)
    evening = local.date() if local.time() >= NIGHT_START else local.date() - timedelta(days=1)
    return datetime.combine(evening, LAST_EVENING_LOOK, zone).astimezone(start.tzinfo)


def leave_at(journey: Journey, home: HomeStop) -> datetime:
    return journey.be_at_first_stop - home.walk - RESERVE


def next_check(now: datetime, leave: datetime) -> datetime | None:
    """The next look at the connection before the alert. None: the alert is what comes next."""
    return next((leave - ahead for ahead in LOOKS_BEFORE_LEAVING if leave - ahead > now), None)


# ----- the message --------------------------------------------------------------------------


def _clock(moment: datetime, zone: ZoneInfo) -> str:
    return f"{moment.astimezone(zone):%H:%M}"


def _minutes(length: timedelta) -> int:
    return round(length.total_seconds() / 60)


def short_title(title: str) -> str:
    return title if len(title) <= TITLE_LENGTH else title[:TITLE_LENGTH - 1].rstrip() + "…"


def _ride_line(leg: Leg, zone: ZoneInfo) -> str:
    direction = f" (yön: {leg.direction})" if leg.direction else ""
    platform = f", peron {leg.platform}" if leg.platform else ""
    delay = f", {leg.delay_minutes} dk gecikmeli" if leg.delay_minutes > 0 else ""
    return f"{_clock(leg.planned_start, zone)} {leg.line}{direction}, durak: {leg.from_stop}{platform}{delay}."


def _way(journey: Journey, start: datetime, zone: ZoneInfo, home: HomeStop | None = None) -> list[str]:
    changes = f"{journey.changes} aktarma" if journey.changes else "Aktarma yok"
    walk = f" Durağa {_minutes(home.walk)} dk yürüyüş hesapta." if home else ""
    lines = [_ride_line(leg, zone) for leg in journey.rides]
    lines.append(f"{changes}, varış {_clock(journey.arrival, zone)}.{walk}")
    late = _minutes(journey.arrival - start)
    if late > 0:
        lines.append(f"Randevuya {late} dk geç kalırsın, daha erken varan bağlantı yok.")
    silent = [leg.line for leg in journey.rides if not leg.live]
    if silent:
        lines.append(f"Canlı bilgi yok: {', '.join(silent)}. Tarife saatini yazdım.")
    return lines


def alert_text(title: str, start: datetime, place: str, journey: Journey, home: HomeStop, now: datetime,
               zone: ZoneInfo, checked: datetime | None = None) -> str:
    """`checked` is set only when the last looks failed: the moment the connection was last seen."""
    left = _minutes(leave_at(journey, home) - now)
    when = f"{left} dakika içinde evden çık." if left > 0 else "Şimdi evden çık."
    lines = [f"🚆 {when} {short_title(title)} {_clock(start, zone)}, {place}.", *_way(journey, start, zone, home)]
    if checked is not None:
        lines.append(f"Son dakika canlı bilgiye bakamadım, bunlar {_clock(checked, zone)} bilgisi.")
    return "\n".join(lines)


def reroute_text(title: str, start: datetime, trouble: Problem, journey: Journey | None, zone: ZoneInfo) -> str:
    where = f"({_clock(trouble.leg.planned_start, zone)}, {trouble.leg.from_stop})"
    if isinstance(trouble, Cancelled):
        what = f"🔁 {trouble.leg.line} {where} iptal."
    else:
        what = f"🔁 Gecikme yüzünden {trouble.leg.line} aktarmasını {where} kaçırıyorsun."
    if journey is None:
        return f"{what} Yeni bağlantı bulamadım, yola kendin bak. {short_title(title)} {_clock(start, zone)}."
    return "\n".join([f"{what} Yeni yol, {short_title(title)} {_clock(start, zone)} için:", *_way(journey, start, zone)])
