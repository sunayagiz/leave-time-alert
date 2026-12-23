"""The watcher minute by minute, with a fake clock, a fake calendar and a fake journey service."""

import logging
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from fake_transit import FakeTransit
from test_rules import BERLIN, HOME, at, ride, walk

from leave_time_alert.rules import Event
from leave_time_alert.transit import Journey
from leave_time_alert.watch import CalendarUnavailable, LeaveWatcher

WAY = Journey((ride("S 6", "14:12", "14:25", platform="2"), walk("14:25", "14:29"),
               ride("RE 5", "14:31", "14:44", "Musterstadt Hbf", "Beispielstadt Hbf")), id="way-1")  # leave at 14:02
NEW = Journey((ride("RE 1", "14:51", "14:58", "Musterstadt Hbf", "Beispielstadt Hbf"),), id="way-2")


class World:
    def __init__(self, folder: Path) -> None:
        self.events, self.transit, self.sent = [], FakeTransit(), []
        self.transit.answer = lambda **_: [WAY]
        self.folder, self.calendar_down, self.reads, self.sending_down = folder, False, 0, False
        self.restart()

    def restart(self) -> None:
        def between(first, last):
            self.reads += 1
            if self.calendar_down:
                raise CalendarUnavailable("no answer")
            return [e for e in self.events if first <= e.start.astimezone(BERLIN).date() <= last]

        self.watcher = LeaveWatcher(between, self.transit, self.send, HOME, BERLIN, self.folder / "leave_alerts.json")

    def send(self, text: str) -> None:
        if self.sending_down:
            raise OSError("offline")
        self.sent.append(text)

    def appointment(self, clock: str = "15:00", title: str = "Diş hekimi",
                    place: str = "Hauptstr. 5, 12345 Musterstadt", notes: str = "") -> None:
        self.events = [Event("a", title, at(clock), place, notes)]

    def run(self, start: str, end: str, day: int = 7, end_day: int | None = None) -> None:
        now = at(start, day)
        while now <= at(end, end_day or day):
            self.watcher.tick(now)
            now += timedelta(minutes=1)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_one_alert_ten_minutes_before_leaving(world: World) -> None:
    world.appointment()
    world.run("08:00", "13:51")
    assert world.sent == []
    world.run("13:52", "15:30")
    assert len(world.sent) == 1
    assert world.sent[0].startswith("🚆 10 dakika içinde evden çık. Diş hekimi 15:00, Hauptstr. 5, 12345 Musterstadt.")


def test_few_questions_and_nothing_private_in_them(world: World) -> None:
    world.appointment("15:00", "Diş hekimi Dr. Gizli", "Praxis Dr. Gizli\nHauptstr. 5, 12345 Musterstadt", "Gizli not")
    world.run("22:00", "15:30", day=6, end_day=7)
    assert world.transit.count("locate") == 1 and world.transit.count("plan") == 4
    assert len(world.transit.asked) < 20
    assert world.transit.asked[0] == ("locate", "Hauptstr. 5, 12345 Musterstadt")
    assert world.transit.asked[1] == ("plan", HOME.id, (52.1, 10.1), at("14:50"), None)
    assert "Gizli" not in repr(world.transit.asked)


def test_the_night_is_quiet(world: World) -> None:
    world.appointment()
    world.run("22:40", "22:59", day=6)
    questions, reads = len(world.transit.asked), world.reads
    world.run("23:00", "06:59", day=6, end_day=7)
    assert questions > 0 and (len(world.transit.asked), world.reads) == (questions, reads)


def test_an_early_train_is_still_announced_at_night(world: World) -> None:
    world.appointment("06:00")
    world.transit.answer = lambda **_: [Journey((ride("S 6", "04:40", "05:30"),))]
    world.run("20:00", "06:00", day=6, end_day=7)
    assert len(world.sent) == 1 and world.sent[0].startswith("🚆 10 dakika içinde") and "04:40 S 6" in world.sent[0]


def test_a_restart_does_not_repeat_the_alert(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:55")
    world.restart()
    world.run("13:56", "15:30")
    assert len(world.sent) == 1


def test_a_new_time_is_worked_out_again_and_may_alert_again(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:55")
    world.appointment("17:00")
    world.transit.answer = lambda **_: [Journey((ride("S 6", "16:12", "16:44"),))]
    world.run("13:56", "17:30")
    assert len(world.sent) == 2 and "Diş hekimi 17:00" in world.sent[1] and "16:12 S 6" in world.sent[1]


def test_a_deleted_appointment_goes_quiet(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:20")
    world.events = []
    world.run("13:21", "15:30")
    assert world.sent == []


def test_a_cancellation_before_the_alert_only_changes_the_way(world: World) -> None:
    world.appointment()
    world.run("08:00", "13:33")
    broken = replace(WAY, legs=(replace(WAY.legs[0], cancelled=True), *WAY.legs[1:]))
    world.transit.answer = lambda **_: [broken, Journey((ride("S 11", "14:10", "14:40"),))]
    world.run("13:34", "14:30")
    assert len(world.sent) == 1 and "S 11" in world.sent[0] and "S 6" not in world.sent[0]


def test_a_cancelled_second_train_gives_one_new_way_from_the_change(world: World) -> None:
    world.appointment()
    world.run("13:00", "14:15")
    world.transit.now_like = lambda way: replace(way, legs=(*way.legs[:2], replace(way.legs[2], cancelled=True)))
    world.transit.answer = lambda **_: [NEW]
    world.run("14:16", "15:30")
    assert len(world.sent) == 2
    assert world.sent[1].startswith("🔁 RE 5 (14:31, Musterstadt Hbf) iptal. Yeni yol") and "14:51 RE 1" in world.sent[1]
    assert world.transit.asked[-1] == ("plan", "id:Musterstadt Hbf", (52.1, 10.1), None, at("14:25"))


def test_a_delay_that_breaks_the_change_gives_one_new_way(world: World) -> None:
    world.appointment()
    world.run("13:00", "14:05")
    late = timedelta(minutes=9)
    first = WAY.legs[0]
    world.transit.now_like = lambda way: replace(way, legs=(replace(first, start=first.start + late, end=first.end + late), *way.legs[1:]))
    world.transit.answer = lambda **_: [NEW]
    world.run("14:06", "15:30")
    assert len(world.sent) == 2 and "RE 5 aktarmasını" in world.sent[1]


def test_the_new_way_from_home_leaves_time_for_the_walk(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:55")
    world.transit.now_like = lambda way: replace(way, legs=(replace(way.legs[0], cancelled=True), *way.legs[1:]))
    world.transit.answer = lambda **_: [NEW]
    world.run("13:56", "15:30")
    kind, stop, _, _, depart = world.transit.asked[-1]
    asked_at = depart - HOME.walk
    assert (kind, stop) == ("plan", HOME.id) and at("13:56") <= asked_at <= at("14:02")
    assert len(world.sent) == 2


def test_no_answer_is_never_silent(world: World) -> None:
    world.appointment()
    world.transit.down = True
    world.run("08:00", "15:30")
    assert world.sent == ["⚠️ Bağlantılara bakamadım. Diş hekimi 15:00, yola kendin bak."]


def test_no_answer_at_the_last_look_uses_the_last_known_way_and_says_so(world: World) -> None:
    world.appointment()
    world.run("08:00", "13:10")
    world.transit.down = True
    world.run("13:11", "13:55")
    assert len(world.sent) == 1 and "bakamadım, bunlar 13:02 bilgisi" in world.sent[0]


def test_losing_live_data_on_the_way_is_said_once(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:55")
    world.transit.down = True
    world.run("13:56", "15:30")
    assert len(world.sent) == 2 and "Gecikme ve iptalleri artık göremiyorum" in world.sent[1]


def test_unknown_and_unclear_addresses_are_said_once(world: World) -> None:
    world.appointment()
    world.transit.position = None
    world.run("08:00", "15:30")
    assert world.sent == ["⚠️ Adresi haritada bulamadım: Hauptstr. 5, 12345 Musterstadt. Diş hekimi 15:00, yola kendin bak."]
    world.appointment("16:00", "Berber", "Hauptstr. 5")
    questions = len(world.transit.asked)
    world.run("15:31", "15:59")
    assert len(world.sent) == 2 and "Adres yarım" in world.sent[1] and len(world.transit.asked) == questions


def test_a_place_within_walking_distance_needs_no_train(world: World) -> None:
    world.appointment()
    world.transit.answer = lambda **_: [Journey((walk("14:42", "14:50"),)), WAY]
    world.run("08:00", "15:30")
    assert world.sent == ["⚠️ Varış yeri ev durağından 8 dk yürüme mesafesinde. Diş hekimi 15:00, yola kendin bak."]


def test_no_connection_is_said_once(world: World) -> None:
    world.appointment()
    world.transit.answer = lambda **_: []
    world.run("08:00", "15:30")
    assert world.sent == ["⚠️ Toplu taşıma bağlantısı bulamadım. Diş hekimi 15:00, yola kendin bak."]


def test_a_calendar_that_stays_away_is_said_once_a_day(world: World) -> None:
    world.calendar_down = True
    world.run("08:00", "08:59")
    assert world.sent == []
    world.run("09:00", "15:00")
    assert world.sent == ["⚠️ Bir saattir takvime bakamıyorum, çıkış uyarısı gelmeyebilir."]


def test_out_for_the_day_means_no_alert_and_no_question(world: World) -> None:
    world.appointment()
    world.run("08:00", "08:05")
    questions = len(world.transit.asked)
    world.watcher.mute(at("08:06"))
    world.restart()  # and a restart does not forget it
    world.run("08:06", "15:30")
    assert world.sent == [] and len(world.transit.asked) == questions
    assert not world.watcher.muted(at("08:00", 8))


def test_an_alert_that_could_not_be_sent_is_sent_again(world: World) -> None:
    world.appointment()
    world.run("13:00", "13:51")
    world.sending_down = True
    with pytest.raises(OSError):
        world.watcher.tick(at("13:52"))
    world.sending_down = False
    world.run("13:53", "15:30")
    assert len(world.sent) == 1


def test_the_log_and_the_saved_file_name_no_address(world: World, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    world.appointment()
    world.run("13:00", "13:20")
    world.transit.down = True
    world.run("13:21", "15:30")
    saved = (world.folder / "leave_alerts.json").read_text(encoding="utf-8")
    for private in ("Hauptstr", "Diş hekimi", HOME.name, HOME.id):
        assert private not in caplog.text
    assert "Hauptstr" not in saved and "Diş hekimi" not in saved


def test_a_damaged_file_is_not_the_end(world: World) -> None:
    (world.folder / "leave_alerts.json").write_text("{", encoding="utf-8")
    world.restart()
    world.appointment()
    world.run("13:00", "13:55")
    assert len(world.sent) == 1
