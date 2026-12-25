"""D298 (owner, 2026-12-25): photo check-ins instead of anything to write. No network."""

from __future__ import annotations

from datetime import timedelta

from supervision.checkins import MORNING_SLOT
from tests.supervision.test_checkins import MON, U, local
from tests.supervision.test_photo_check_ins import TestWhenOneIsAsked, photo_env, photos


def written(e):
    return [r for r in e.rows() if r["kind"] is None and r["status"] != "skipped"]


def test_nothing_to_write_at_any_level(tmp_path) -> None:
    e = photo_env(tmp_path, score=0.6)                       # level 2: two text check-ins a day before
    e.svc.morning_on = e.svc.photo_instead = True
    for hour in (8, 9, 11, 14):
        e.svc.tick(local(MON, hour))
    assert written(e) == [] and len(photos(e)) == 1


def test_an_open_report_is_closed_without_a_miss(tmp_path) -> None:
    e = photo_env(tmp_path)
    e.svc.morning_on = True
    for minute in range(0, 200, 10):
        e.svc.tick(local(MON, 7) + timedelta(minutes=minute))
    assert [r["status"] for r in e.rows() if r["slot_index"] == MORNING_SLOT] == ["sent"]
    e.svc.photo_instead = True
    e.svc.tick(local(MON, 11))
    e.svc.tick(local(MON, 18))
    assert [r["status"] for r in e.rows() if r["slot_index"] == MORNING_SLOT] == ["skipped"]


def test_photos_switched_off_brings_the_writing_back(tmp_path) -> None:
    e = photo_env(tmp_path, score=0.6)
    e.svc.morning_on = e.svc.photo_instead = True
    e.svc.photo_consent.set(U, False, now=local(MON, 8))
    e.svc.tick(local(MON, 9))
    assert MORNING_SLOT in [r["slot_index"] for r in written(e)] and len(written(e)) == 3


def test_one_more_photo_a_week(tmp_path) -> None:
    (tmp_path / "a").mkdir(), (tmp_path / "b").mkdir()
    counts = []
    for name, instead in (("a", False), ("b", True)):
        e = photo_env(tmp_path / name)
        e.svc.photo_instead = instead
        TestWhenOneIsAsked._week(e, 9)
        counts.append(len([r for r in photos(e) if r["status"] != "skipped"]))
    assert counts == [1, 2]


def test_a_health_break_asks_for_neither(tmp_path) -> None:
    e = photo_env(tmp_path)
    e.svc.morning_on = e.svc.photo_instead = True
    e.svc.resting = lambda now: True
    for hour in range(8, 20):
        e.svc.tick(local(MON, hour))
    assert written(e) == [] and all(r["status"] != "sent" for r in photos(e))
