"""D327 (owner, 2026-12-30): the morning report as the only check-in. Made-up ids; no network."""

from __future__ import annotations

from datetime import datetime, timezone

from infrastructure.database import Database as CoreDatabase
from supervision.checkins import MORNING_SLOT
from system.wearer_locale import WearerLocaleStore
from tests.migrated import apply_all_migrations
from tests.supervision.test_checkins import MON, U, Env, local


def planned(e):
    return [r["slot_index"] for r in e.rows() if r["status"] != "skipped"]


def test_only_the_report_is_asked_also_under_supervision(tmp_path) -> None:
    e = Env(tmp_path, score=0.6)
    e.svc.morning_on, e.svc.morning_only = True, lambda: True
    e.svc._is_strict = lambda: True
    for hour in range(8, 21):
        e.svc.tick(local(MON, hour))
    assert planned(e) == [MORNING_SLOT]


def test_planned_ones_are_dropped_without_a_miss(tmp_path) -> None:
    e = Env(tmp_path, score=0.6)
    e.svc.morning_on = True
    e.svc.tick(local(MON, 7))
    assert len(planned(e)) == 3
    e.svc.morning_only = lambda: True
    e.svc.tick(local(MON, 7, 5))
    assert planned(e) == [MORNING_SLOT]


def test_the_report_switched_off_brings_the_others_back(tmp_path) -> None:
    e = Env(tmp_path, score=0.6)
    e.svc.morning_on, e.svc.morning_only, e.svc.morning_enabled = True, lambda: True, lambda: False
    e.svc.tick(local(MON, 7))
    assert planned(e) == [0, 1]


def test_asked_about_check_ins_the_rule_is_told(tmp_path) -> None:
    e = Env(tmp_path)
    assert "random" not in e.svc.today_text(U, local(MON, 9))
    e.svc.morning_on, e.svc.morning_only = True, lambda: True
    assert "one check-in a day: the morning report" in e.svc.today_text(U, local(MON, 9))


def test_it_is_stored(tmp_path) -> None:
    core = CoreDatabase(tmp_path / "w.db")
    apply_all_migrations(core)
    store, now = WearerLocaleStore(core), datetime(2026, 12, 30, tzinfo=timezone.utc)
    assert store.get().morning_only is False
    store.set_morning_only(True, now=now)
    assert store.get().morning_only is True
    store.set_morning_only(False, now=now)
    assert store.get().morning_only is False
