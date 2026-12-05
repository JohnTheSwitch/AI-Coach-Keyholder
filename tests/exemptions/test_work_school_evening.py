"""D108 (owner, 2026-12-05, "A"): a school or work exemption of a day or less ends at 18:00 local the same day.
Live, 4 Dec: a 24-hour PE exemption was relocked at 01:53 the next night and still counted on time."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from infrastructure.time_format import parse_iso
from tests.exemptions.test_exemption_opening import World
from tests.system.test_penalty_pipeline import NOW

PRAGUE = ZoneInfo("Europe/Prague")
EVENING = datetime(2026, 11, 4, 17, 0, tzinfo=timezone.utc)      # 18:00 in Prague (CET) on NOW's day; NOW is 11:00 there


def world(tmp_path, zone=PRAGUE):
    w = World(tmp_path)
    w.service.local_zone = zone
    return w


def ends(w):
    return parse_iso(w.exemption()["expires_at"])


class TestSameEvening:
    def test_a_school_day_ends_at_six_in_the_evening(self, tmp_path) -> None:
        w = world(tmp_path)
        w.approve(w.request("work_school", 24))
        assert ends(w) == EVENING
        assert w.opening.opens == [7.0]                                         # Chaster's opening shows the same end
        text = w.notices("exemption_decision")[0]["text"]
        assert "approved until 18:00" in text and "ends when you're home" in text and "1 day" not in text

    def test_a_short_one_keeps_its_own_end(self, tmp_path) -> None:
        w = world(tmp_path)
        w.approve(w.request("work_school", 3))
        assert ends(w) == NOW + timedelta(hours=3) and w.opening.opens == [3]
        assert "approved for 3 hours" in w.notices("exemption_decision")[0]["text"]

    def test_asked_late_in_the_afternoon_it_still_gets_three_hours(self, tmp_path) -> None:
        w = world(tmp_path)
        at = NOW + timedelta(hours=5, minutes=30)                                 # 16:30 local
        w.approve(w.request("work_school", 24, at=at), at)
        assert ends(w) == at + timedelta(hours=3)

    def test_other_categories_and_trips_are_unchanged(self, tmp_path) -> None:
        w = world(tmp_path)
        w.approve(w.request("family", 24))
        assert ends(w) == NOW + timedelta(hours=24)
        w2 = world(tmp_path / "trip")
        w2.approve(w2.request("work_school", 72))
        assert ends(w2) == NOW + timedelta(hours=72)

    def test_without_a_zone_nothing_changes(self, tmp_path) -> None:
        w = world(tmp_path, zone=None)
        w.approve(w.request("work_school", 24))
        assert ends(w) == NOW + timedelta(hours=24)

    def test_relocked_after_the_evening_is_late(self, tmp_path) -> None:
        w = world(tmp_path)
        w.approve(w.request("work_school", 24))
        at_two = EVENING + timedelta(hours=8)                                     # 02:00 the next night, like 4 Dec
        assert "after the approved time" in w.service._settle(w.exemption(), at_two, at_two)
