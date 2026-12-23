"""The journey service Transitous (https://transitous.org), which runs MOTIS.

Its conditions: open source, not commercial, a User-Agent with name, version and contact,
and a visible link to https://transitous.org/sources/.

Stops, addresses and times stand in the request address, because MOTIS takes them only there.
So no error raised here quotes a request, and the program that uses this must keep the log
line httpx writes for each request switched off (`logging.getLogger("httpx")`, level WARNING).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from leave_time_alert import __version__
from leave_time_alert.transit import Journey, Leg, TransitError

BASE_URL = "https://api.transitous.org/api/"
PROJECT_URL = "https://github.com/sunayagiz/leave-time-alert"
TIMEOUT_S = 30.0
CONNECTIONS = 5
SIGNS = {"s", "u", "bahnhof"}  # "S+U Musterplatz Bhf" is Musterplatz
KINDS = {"BUS": "Bus", "COACH": "Bus", "TRAM": "Tram", "SUBWAY": "U-Bahn"}


class Transitous:
    def __init__(self, contact: str = PROJECT_URL, http: httpx.Client | None = None) -> None:
        """`contact` is a web or e-mail address. Whoever runs a changed copy puts their own here."""
        self._http = http or httpx.Client(timeout=TIMEOUT_S)
        self._headers = {"User-Agent": f"leave-time-alert/{__version__} (+{contact})"}

    # ----- places ------------------------------------------------------------------------

    def find_stop(self, name: str) -> tuple[str, str] | None:
        match = self._stop(name)
        return (match["id"], ", ".join(dict.fromkeys([match["name"], *_default_area(match)]))) if match else None

    def _stop(self, name: str) -> dict | None:
        """The stop whose name and town hold every word of `name`, with the fewest other words in its name.
        Stops only long-distance coaches use are left out."""
        wanted = _words(name)
        fitting = [match for match in self._matches(name, "STOP")
                   if wanted <= _words(" ".join([match["name"], *_areas(match)])) and match.get("modes") != ["COACH"]]
        return min(fitting, key=lambda match: len(_words(match["name"]) - wanted - SIGNS), default=None) if wanted else None

    def locate(self, address: str) -> tuple[float, float] | None:
        """An address counts only when street and town both fit: the same street exists in many towns."""
        street, _, town = address.partition(", ")
        if not town:  # a station
            stop = self._stop(address)
            return (stop["lat"], stop["lon"]) if stop else None
        wanted_street, number = _street(street)
        postcode = re.search(r"\b\d{5}\b", town)
        town_words = _words(re.sub(r"\b\d{5}\b", "", town))
        best = None
        for match in self._matches(address, "ADDRESS"):
            if _street(match.get("street") or match["name"])[0] != wanted_street:
                continue
            same_code = bool(postcode) and match.get("zip") == postcode.group()
            same_town = town_words <= _words(" ".join(_areas(match)))
            if not (same_code or (same_town and not (postcode and match.get("zip")))):
                continue
            position = (match["lat"], match["lon"])
            if _fold(match.get("houseNumber") or "") == number:
                return position
            best = best or position
        return best

    def _matches(self, text: str, kind: str) -> list[dict]:
        found = self._get("v1/geocode", {"text": text, "type": kind, "language": "de"})
        return [match for match in found if match.get("country") in (None, "", "DE")]

    # ----- journeys ----------------------------------------------------------------------------

    def plan(self, from_stop: str, to: tuple[float, float], *, arrive_by: datetime | None = None,
             depart_at: datetime | None = None) -> list[Journey]:
        moment = arrive_by or depart_at or datetime.now(timezone.utc)
        answer = self._get("v6/plan", {
            "fromPlace": from_stop, "toPlace": f"{to[0]},{to[1]}", "time": _iso(moment),
            "arriveBy": "true" if arrive_by else "false", "numItineraries": CONNECTIONS,
            "detailedLegs": "false", "detailedTransfers": "false", "language": "de",
        })
        return [_journey(found) for found in [*answer["itineraries"], *answer.get("direct", [])]]

    def refresh(self, journey: Journey) -> Journey:
        return _journey(self._get("v6/refresh-itinerary", {
            "itineraryId": journey.id, "detailedLegs": "false", "detailedTransfers": "false", "language": "de",
        }))

    def _get(self, path: str, params: dict):
        try:
            response = self._http.get(BASE_URL + path, params=params, headers=self._headers)
        except httpx.HTTPError as exc:
            raise TransitError(f"no answer ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise TransitError(f"answered with status {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise TransitError("the answer is not JSON") from None


# ----- reading the answers ----------------------------------------------------------------------


def _journey(found: dict) -> Journey:
    try:
        return Journey(tuple(_leg(leg) for leg in found["legs"]), id=found.get("id", ""))
    except (KeyError, TypeError, ValueError) as exc:
        raise TransitError(f"the answer has another form than expected ({type(exc).__name__})") from None


def _leg(leg: dict) -> Leg:
    start, stop = leg["from"], leg["to"]
    line = "" if leg["mode"] == "WALK" else _line(leg["mode"], leg.get("displayName") or leg.get("routeShortName") or "")
    return Leg(
        line=line,
        from_stop=start["name"], to_stop=stop["name"],
        planned_start=_time(leg["scheduledStartTime"]), start=_time(leg["startTime"]),
        planned_end=_time(leg["scheduledEndTime"]), end=_time(leg["endTime"]),
        direction=leg.get("headsign") or "",
        platform=start.get("track") or start.get("scheduledTrack") or "",
        from_id=start.get("stopId") or "", to_id=stop.get("stopId") or "",
        cancelled=bool(leg.get("cancelled") or (line and (start.get("cancelled") or stop.get("cancelled")))),
        live=bool(leg["realTime"]),
    )


def _line(mode: str, name: str) -> str:
    """Buses and trams are often named by a bare number."""
    kind = KINDS.get(mode, "")
    return f"{kind} {name}" if kind and name.isdigit() else name or kind or mode


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _areas(match: dict) -> list[str]:
    return [area["name"] for area in match.get("areas") or []]


def _default_area(match: dict) -> list[str]:
    return [area["name"] for area in match.get("areas") or [] if area.get("default")][:1]


def _fold(text: str) -> str:
    folded = text.casefold().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    folded = re.sub(r"\bhbf\b|\bhauptbf\b", "hauptbahnhof", folded)
    return re.sub(r"\bb(?:h)?f\b", "bahnhof", folded).strip()


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", _fold(text)))


def _street(text: str) -> tuple[str, str]:
    """Street name in one spelling, and the house number: "Haupt-Str. 5 a" and "Hauptstraße 5a" are the same."""
    found = re.match(r"(.*?)\s*(\d+\s?[a-z]?(?:\s?-\s?\d+)?)?$", _fold(text))
    name = re.sub(r"str(?:\.|asse)?$", "strasse", found[1].strip())
    return re.sub(r"[\s\-.]", "", name), re.sub(r"\s", "", found[2] or "")
