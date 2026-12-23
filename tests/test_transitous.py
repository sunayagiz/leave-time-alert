"""The Transitous client against made-up answers in the form of the MOTIS interface description. No network."""

from datetime import timedelta

import httpx
import pytest
from test_rules import at

from leave_time_alert.transit import Journey, TransitError
from leave_time_alert.transitous import PROJECT_URL, Transitous


def place(name: str, **more) -> dict:
    return {"name": name, "lat": 52.1, "lon": 10.1, **more}


def leg(mode: str, a: dict, b: dict, planned: str, start: str, planned_end: str, end: str, **more) -> dict:
    return {"mode": mode, "from": a, "to": b, "scheduledStartTime": planned, "startTime": start,
            "scheduledEndTime": planned_end, "endTime": end, "realTime": False, "scheduled": True, "duration": 0, **more}


RIDE = leg("SUBURBAN", place("Musterplatz", stopId="de:1", track="2", scheduledTrack="1"), place("Musterstadt Hbf", stopId="de:2"),
           "2026-12-07T13:12:00Z", "2026-12-07T13:16:00Z", "2026-12-07T13:25:00Z", "2026-12-07T13:28:00Z",
           displayName="S 6", headsign="Nordstadt Hbf", realTime=True)
WALK = leg("WALK", place("Musterstadt Hbf", stopId="de:2"), place("END"), "2026-12-07T13:28:00Z", "2026-12-07T13:28:00Z",
           "2026-12-07T13:33:00Z", "2026-12-07T13:33:00Z")


def client(answer, asked: list | None = None, status: int = 200) -> Transitous:
    def handle(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(status, json=answer)

    return Transitous(http=httpx.Client(transport=httpx.MockTransport(handle)))


def test_a_connection_is_read_with_delay_platform_and_live_mark() -> None:
    asked: list[httpx.Request] = []
    service = client({"itineraries": [{"id": "x1", "legs": [RIDE, WALK]}], "direct": []}, asked)
    (way,) = service.plan("de:1", (52.1, 10.1), arrive_by=at("14:50"))
    (ride,) = way.rides
    assert (ride.line, ride.direction, ride.platform, ride.delay_minutes, ride.live) == ("S 6", "Nordstadt Hbf", "2", 4, True)
    assert (ride.from_id, ride.to_id, way.id) == ("de:1", "de:2", "x1")
    assert way.arrival == at("14:33") and way.walking == timedelta(minutes=5)
    query = asked[0].url.params
    assert (query["fromPlace"], query["toPlace"], query["time"], query["arriveBy"]) == (
        "de:1", "52.1,10.1", "2026-12-07T13:50:00Z", "true")


def test_every_request_names_program_version_and_project() -> None:
    asked: list[httpx.Request] = []
    client([], asked).find_stop("Musterplatz")
    agent = asked[0].headers["User-Agent"]
    assert agent.startswith("leave-time-alert/") and PROJECT_URL in agent and "@" not in agent


@pytest.mark.parametrize("change", [
    {"cancelled": True},
    {"from": {**RIDE["from"], "cancelled": True}},
    {"to": {**RIDE["to"], "cancelled": True}},
])
def test_a_cancelled_trip_or_stop_is_a_cancelled_ride(change) -> None:
    (way,) = client({"itineraries": [{"legs": [{**RIDE, **change}]}]}).plan("de:1", (52.1, 10.1), depart_at=at("14:00"))
    assert way.rides[0].cancelled


def test_refresh_asks_for_the_same_way() -> None:
    asked: list[httpx.Request] = []
    service = client({"id": "x1", "legs": [RIDE]}, asked)
    way = service.refresh(Journey((), "x1"))
    assert way.id == "x1" and asked[0].url.params["itineraryId"] == "x1"


@pytest.mark.parametrize("mode, name, line", [
    ("BUS", "630", "Bus 630"), ("TRAM", "5", "Tram 5"), ("BUS", "X30", "X30"), ("SUBURBAN", "S1", "S1"), ("BUS", None, "Bus"),
])
def test_a_bare_number_gets_its_kind(mode, name, line) -> None:
    found = {**RIDE, "mode": mode, "displayName": name}
    (way,) = client({"itineraries": [{"legs": [found]}]}).plan("de:1", (52.1, 10.1), depart_at=at("14:00"))
    assert way.rides[0].line == line


# ----- places ----------------------------------------------------------------------------------


def match(name: str, town: str, **more) -> dict:
    return {"type": "ADDRESS", "name": name, "id": "i", "lat": 52.5, "lon": 10.5, "country": "DE", "score": 1, "tokens": [],
            "areas": [{"name": "Musterland", "adminLevel": 4, "matched": False},
                      {"name": town, "adminLevel": 8, "matched": True, "default": True}], **more}


def test_an_address_needs_the_right_street_and_town() -> None:
    wrong_town = match("Hauptstraße", "Neustadt", street="Hauptstraße", houseNumber="5", zip="54321", lat=1.0)
    wrong_street = match("Hauptweg", "Musterstadt", street="Hauptweg", houseNumber="5", zip="12345", lat=2.0)
    street_only = match("Hauptstraße", "Musterstadt", street="Hauptstraße", zip="12345", lat=3.0)
    right = match("Hauptstraße", "Musterstadt", street="Hauptstraße", houseNumber="5", zip="12345", lat=4.0)
    assert client([wrong_town, wrong_street, street_only, right]).locate("Hauptstr. 5, 12345 Musterstadt") == (4.0, 10.5)
    assert client([wrong_town, wrong_street, street_only]).locate("Hauptstr. 5, 12345 Musterstadt") == (3.0, 10.5)
    assert client([wrong_town, wrong_street]).locate("Hauptstr. 5, 12345 Musterstadt") is None
    assert client([wrong_town, right]).locate("Hauptstr. 5, Musterstadt") == (4.0, 10.5)


def test_a_place_outside_germany_is_not_taken() -> None:
    assert client([match("Hauptstraße 5", "Musterstadt", street="Hauptstraße", country="AT")]).locate("Hauptstr. 5, Musterstadt") is None


def test_a_stop_is_found_by_name_and_town() -> None:
    stops = [match("Musterplatz", "Neustadt", id="de:9"), match("Musterplatz", "Musterstadt", id="de:1")]
    assert client(stops).find_stop("Musterplatz, Musterstadt") == ("de:1", "Musterplatz, Musterstadt")
    assert client(stops).find_stop("Musterplatz, Altstadt") is None
    longer_first = [match("Musterplatz-Süd", "Musterstadt", id="de:7"), match("Musterplatz", "Musterstadt", id="de:1")]
    assert client(longer_first).find_stop("Musterplatz, Musterstadt") == ("de:1", "Musterplatz, Musterstadt")
    coach = match("Musterstadt Musterplatz", "Musterstadt", id="coach", modes=["COACH"])
    signs = match("S+U Musterplatz Bhf (Musterstadt)", "Musterstadt", id="de:1", modes=["SUBWAY", "BUS"])
    assert client([coach, longer_first[0], signs]).find_stop("Musterplatz, Musterstadt")[0] == "de:1"
    station = [match("Musterstadt Hauptbahnhof", "Musterstadt", lat=7.0)]
    assert client(station).locate("Musterstadt Hbf") == (7.0, 10.5)


# ----- trouble -------------------------------------------------------------------------------------


@pytest.mark.parametrize("service", [
    client(httpx.ConnectTimeout("https://api.transitous.org/?text=Geheimstr")),
    client({}, status=429), client({}, status=500),
    client({"itineraries": [{"legs": [{"mode": "BUS"}]}]}),
])
def test_trouble_is_one_kind_of_error_without_the_request(service) -> None:
    with pytest.raises(TransitError) as caught:
        service.plan("de:geheim", (52.1, 10.1))
    assert "geheim" not in str(caught.value).lower() and "http" not in str(caught.value)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None
