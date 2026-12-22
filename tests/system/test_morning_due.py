"""D271 (owner, 2026-12-22): a wearer's own workday deadline of the morning report. Made-up ids; no network."""

from __future__ import annotations

from datetime import date, datetime, time, timezone

import pytest

from infrastructure.database import Database as CoreDatabase
from system.wearer_locale import WearerLocaleStore
from tests.migrated import apply_all_migrations
from tests.supervision.test_checkins import Env

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)


def test_it_is_stored_and_kept_within_bounds(tmp_path) -> None:
    core = CoreDatabase(tmp_path / "w.db")
    apply_all_migrations(core)
    store = WearerLocaleStore(core)
    assert store.get().morning_due_workday is None
    store.set_check_in_answer_minutes(180, now=NOW)
    store.set_morning_due_workday("18:00", now=NOW)
    assert (store.get().morning_due_workday, store.get().check_in_answer_minutes) == ("18:00", 180)
    for bad in ("09:00", "22:00", "soon"):
        with pytest.raises(ValueError):
            store.set_morning_due_workday(bad, now=NOW)


def test_only_the_workday_deadline_moves(tmp_path) -> None:
    e = Env(tmp_path)
    monday, saturday = date(2026, 10, 12), date(2026, 10, 17)
    local = lambda d: e.svc._cfg.local(e.svc._morning_base(d)).time()
    assert (local(monday), local(saturday)) == (time(12, 0), time(13, 0))
    e.svc.morning_due_workday = time(18, 0)
    assert (local(monday), local(saturday)) == (time(18, 0), time(13, 0))
