"""Rules of the "leave now" alert: which appointments, which way, when, and in which words. No network."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from leave_time_alert import rules
from leave_time_alert.rules import Destination, Event, HomeStop, destination_of, first_check, leave_at, next_check
from leave_time_alert.transit import Cancelled, Journey, Leg, MissedConnection, choose, problem

BERLIN = ZoneInfo("Europe/Berlin")
HOME = HomeStop("de:1", "Musterplatz", timedelta(minutes=7))


def at(clock: str, day: int = 7) -> datetime:
    return datetime.fromisoformat(f"2026-12-{day:02d} {clock}").replace(tzinfo=BERLIN).astimezone(timezone.utc)


def ride(line: str, start: str, end: str, a: str = "Musterplatz", b: str = "Musterstadt Hbf", late: int = 0, **more) -> Leg:
    delay = timedelta(minutes=late)
    return Leg(line=line, from_stop=a, to_stop=b, from_id=f"id:{a}", to_id=f"id:{b}", planned_start=at(start),
               start=at(start) + delay, planned_end=at(end), end=at(end) + delay, **{"live": True, **more})


def walk(start: str, end: str) -> Leg:
    return Leg(line="", from_stop="", to_stop="", planned_start=at(start), start=at(start), planned_end=at(end), end=at(end))


def two_rides(first_late: int = 0, **second) -> Journey:
    return Journey((ride("S 6", "14:12", "14:25", late=first_late, direction="Nordstadt Hbf", platform="2"), walk("14:25", "14:29"),
                    ride("RE 5", "14:31", "14:44", "Musterstadt Hbf", "Beispielstadt Hbf", platform="4", **second), walk("14:44", "14:48")))


# ----- which appointments ----------------------------------------------------------


ADDRESS = "Hauptstr. 5, 12345 Musterstadt"


def appointment(title: str = "Diş hekimi", place: str = "", **more) -> Event:
    return Event("a", title, **{"start": at("15:00"), "place": place, **more})


@pytest.mark.parametrize("place, sent", [
    (ADDRESS, ADDRESS),
    ("Praxis Dr. Beispiel\nHauptstr. 5, 12345 Musterstadt, Deutschland", ADDRESS),
    ("Praxis Dr. Beispiel Hauptstraße 12a, Musterstadt", "Hauptstraße 12a, Musterstadt"),
    ("Neustädter Straße 5\n54321 Neustadt", "Neustädter Straße 5, 54321 Neustadt"),
    ("Am Alten Markt 3, 12345 Musterstadt", "Am Alten Markt 3, 12345 Musterstadt"),
    ("Musterstadt Hbf", "Musterstadt Hbf"),
])
def test_only_the_address_part_of_the_place_is_kept(place, sent) -> None:
    assert destination_of(appointment(place=place)) == Destination(text=sent)


def test_stored_coordinates_are_used_instead_of_any_text() -> None:
    found = appointment(place=f"Praxis Dr. Beispiel\n{ADDRESS}", position=(52.1234, 10.1234))
    assert destination_of(found) == Destination(position=(52.1234, 10.1234))


@pytest.mark.parametrize("event", [
    appointment("Tatil", ADDRESS, start=None),
    appointment(),
    appointment("Toplantı", "Ofis"),
    appointment("İlk Yardım (online)", ADDRESS),
    appointment("Görüşme", "https://example.com/oda"),
    appointment("Görüşme", "Microsoft Teams"),
    appointment("Görüşme", ADDRESS, notes="https://us02web.zoom.us/j/1"),
    appointment(place=ADDRESS, cancelled=True),
])
def test_no_alert_for(event) -> None:
    assert destination_of(event) is None


def test_an_ordinary_link_in_the_notes_does_not_make_it_online() -> None:
    assert destination_of(appointment(place=ADDRESS, notes="Bestätigung: https://praxis.example/termin")) is not None


@pytest.mark.parametrize("place", ["Hauptstr. 5", "12345 Musterstadt", "Hauptbahnhof"])
def test_half_an_address_is_unclear_and_never_guessed(place) -> None:
    found = destination_of(appointment(place=place))
    assert found == Destination() and not found.known


# ----- which way ---------------------------------------------------------------------


def test_a_way_that_holds_has_no_problem() -> None:
    assert problem(two_rides(), at("14:00")) is None
    assert problem(two_rides(first_late=2), at("14:00")) is None  # exactly reached


def test_a_delay_that_breaks_the_change_is_found() -> None:
    found = problem(two_rides(first_late=3), at("14:00"))
    assert isinstance(found, MissedConnection)
    assert (found.leg.line, found.stop_id, found.ready_at) == ("RE 5", "id:Musterstadt Hbf", at("14:28"))


def test_a_delayed_second_train_still_waits() -> None:
    assert problem(two_rides(first_late=8, late=10), at("14:00")) is None


def test_a_cancelled_train_is_found_with_the_place_to_go_on_from() -> None:
    second = problem(two_rides(cancelled=True), at("14:00"))
    assert isinstance(second, Cancelled) and second.leg.line == "RE 5"
    assert (second.stop_id, second.ready_at) == ("id:Musterstadt Hbf", at("14:25"))
    first = problem(Journey((ride("S 6", "14:12", "14:25", cancelled=True),)), at("14:00"))
    assert isinstance(first, Cancelled) and first.stop_id == "id:Musterplatz"


def test_what_lies_behind_is_no_problem() -> None:
    assert problem(two_rides(first_late=3), at("14:50")) is None


def test_the_latest_way_that_arrives_in_time_and_holds_is_chosen() -> None:
    early = Journey((ride("S 6", "13:12", "13:40"),))
    late = Journey((ride("S 6", "13:42", "14:10"),))
    broken = Journey((ride("S 6", "13:52", "14:20", cancelled=True),))
    too_late = Journey((ride("S 6", "14:12", "14:40"),))
    delayed = Journey((ride("S 11", "13:45", "14:15", late=20),))
    assert choose([early, too_late, broken, delayed, late], at("14:30")) is late


def test_when_nothing_arrives_in_time_the_earliest_arrival_is_chosen() -> None:
    a, b = Journey((ride("S 6", "14:12", "14:40"),)), Journey((ride("S 6", "14:42", "15:10"),))
    assert choose([b, a], at("14:30")) is a
    assert choose([], at("14:30")) is None
    assert choose([Journey((ride("S 6", "14:12", "14:40", cancelled=True),))], at("14:30")) is None


# ----- when ------------------------------------------------------------------------------


def test_leaving_time_counts_the_walk_and_a_reserve() -> None:
    assert leave_at(two_rides(), HOME) == at("14:02")  # 14:12 - 7 walk - 3 reserve


def test_a_delay_never_moves_the_leaving_time_later() -> None:
    assert leave_at(two_rides(first_late=12), HOME) == at("14:02")


def test_a_walk_to_another_stop_counts_too() -> None:
    way = Journey((walk("14:05", "14:10"), ride("U 1", "14:12", "14:25")))
    assert leave_at(way, HOME) == at("13:57")


def test_first_look_is_twelve_hours_before_but_never_at_night() -> None:
    assert first_check(at("20:00"), BERLIN) == at("08:00")
    assert first_check(at("08:00"), BERLIN) == at("20:00", 6)
    assert first_check(at("11:30"), BERLIN) == at("22:45", 6)
    assert first_check(at("14:00"), BERLIN) == at("22:45", 6)


def test_later_looks_come_60_30_and_15_minutes_before_leaving() -> None:
    leave = at("14:02")
    assert next_check(at("09:00"), leave) == at("13:02")
    assert next_check(at("13:02"), leave) == at("13:32")
    assert next_check(at("13:40"), leave) == at("13:47")
    assert next_check(at("13:47"), leave) is None


def test_the_clock_change_does_not_shift_the_leaving_time() -> None:
    # Summer time ends on 2026-10-25 at 03:00. Real minutes count, not the hands of the clock.
    start = datetime(2026, 10, 25, 3, 30, tzinfo=BERLIN).astimezone(timezone.utc)
    leg = Leg("N 1", "a", "b", start, start, start + timedelta(minutes=20), start + timedelta(minutes=20))
    leave = leave_at(Journey((leg,)), HomeStop("x", "a", timedelta(minutes=57)))
    assert start - leave == timedelta(hours=1)
    assert leave.astimezone(BERLIN).strftime("%H:%M") == "02:30"


# ----- in which words -----------------------------------------------------------------------


def alert(way: Journey, now: str = "13:52", start: str = "15:00", **more) -> str:
    return rules.alert_text("Diş hekimi", at(start), "Hauptstr. 5, Musterstadt", way, HOME, at(now), BERLIN, **more)


def test_the_alert_names_line_stop_time_delay_platform_and_changes() -> None:
    assert alert(two_rides(first_late=2)) == (
        "🚆 10 dakika içinde evden çık. Diş hekimi 15:00, Hauptstr. 5, Musterstadt.\n"
        "14:12 S 6 (yön: Nordstadt Hbf), durak: Musterplatz, peron 2, 2 dk gecikmeli.\n"
        "14:31 RE 5, durak: Musterstadt Hbf, peron 4.\n"
        "1 aktarma, varış 14:48. Durağa 7 dk yürüyüş hesapta."
    )


def test_a_direct_way_and_a_late_look() -> None:
    text = alert(Journey((ride("Bus 132", "14:12", "14:40"),)), now="14:03")
    assert text.startswith("🚆 Şimdi evden çık.") and "Aktarma yok, varış 14:40." in text


def test_a_way_that_comes_too_late_says_so() -> None:
    assert "Randevuya 10 dk geç kalırsın, daha erken varan bağlantı yok." in alert(two_rides(), start="14:38")


def test_missing_live_data_is_said_and_never_looks_like_on_time() -> None:
    assert "Canlı bilgi yok: RE 5. Tarife saatini yazdım." in alert(two_rides(live=False))
    assert "Canlı bilgi" not in alert(two_rides())


def test_an_answer_that_could_not_be_renewed_is_said() -> None:
    assert "Son dakika canlı bilgiye bakamadım" in alert(two_rides(), checked=at("13:02"))


def test_the_new_way_after_a_cancellation_and_a_missed_change() -> None:
    new = Journey((ride("RE 1", "14:51", "15:04", "Musterstadt Hbf", "Beispielstadt Hbf"),))
    cancelled = problem(two_rides(cancelled=True), at("14:00"))
    text = rules.reroute_text("Diş hekimi", at("15:00"), cancelled, new, BERLIN)
    assert text == ("🔁 RE 5 (14:31, Musterstadt Hbf) iptal. Yeni yol, Diş hekimi 15:00 için:\n"
                    "14:51 RE 1, durak: Musterstadt Hbf.\n"
                    "Aktarma yok, varış 15:04.\n"
                    "Randevuya 4 dk geç kalırsın, daha erken varan bağlantı yok.")
    missed = problem(two_rides(first_late=9), at("14:00"))
    assert rules.reroute_text("Diş hekimi", at("15:00"), missed, new, BERLIN).startswith(
        "🔁 Gecikme yüzünden RE 5 aktarmasını (14:31, Musterstadt Hbf) kaçırıyorsun.")
    assert "Yeni bağlantı bulamadım" in rules.reroute_text("Diş hekimi", at("15:00"), missed, None, BERLIN)
