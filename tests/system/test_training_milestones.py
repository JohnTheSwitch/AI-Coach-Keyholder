"""D251 (owner, 2026-12-20, idea 8): a streak of clean days whose planned full training was done; 5, 10 and 20 days (then every 10) pay
progress toward a token, and the day's effect line says so."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from system.daily_evaluation import milestone_reward
from tests.system.test_daily_evaluation import MON, U, World, local


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    world.task.training_milestones = True
    return world


def session(w, d: date, status: str, key: str = "training:legs_b", outcome: str | None = None) -> None:
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, outcome) "
                   "VALUES (?, ?, ?, ?, 'x', ?, ?, ?, ?)", (f"o{d}{key}", U, d.isoformat(), key, local(d, 8).isoformat(), status,
                                                            local(d, 8).isoformat(), outcome))


def test_the_rewards() -> None:
    assert milestone_reward(5) == Decimal("0.25") and milestone_reward(10) == Decimal("0.5") and milestone_reward(20) == Decimal("1.0")
    assert milestone_reward(30) == milestone_reward(40) == Decimal("0.5") and milestone_reward(25) == milestone_reward(4) == Decimal(0)


def test_five_training_clean_days_pay_the_first_milestone(w) -> None:
    for i in range(5):
        d = MON + timedelta(days=i)
        if i == 1:
            session(w, d, "passed", outcome="verified")
        if i == 3:
            session(w, d, "cancelled", outcome="plans")
        if i == 2:
            session(w, d, "skipped", key="training:short:upper_short", outcome="missed")      # optional: never against it
        w.task.run(local(d + timedelta(days=1), 0, 5))
    rows = w.rows()
    assert [r["training_streak_after"] for r in rows] == [1, 2, 3, 4, 5]
    assert rows[-1]["milestone_bonus"] == "0.25" and all(r["milestone_bonus"] is None for r in rows[:-1])


def test_a_missed_full_session_breaks_it(w) -> None:
    for i in range(3):
        d = MON + timedelta(days=i)
        if i == 1:
            session(w, d, "failed", outcome="missed")
        w.task.run(local(d + timedelta(days=1), 0, 5))
    assert [r["training_streak_after"] for r in w.rows()] == [1, 0, 1]


def test_on_a_health_break_it_stands_still_and_the_day_still_earns(w) -> None:
    for i in range(3):
        w.task.resting_on = (lambda start, end: True) if i == 1 else None                       # D290
        w.task.run(local(MON + timedelta(days=i + 1), 0, 5))
    rows = w.rows()
    assert [r["training_streak_after"] for r in rows] == [1, None, 2]
    assert rows[1]["clean"] == 1 and Decimal(rows[1]["progress"]) > 0 and not rows[1]["paused"]


def test_off_for_other_wearers(tmp_path) -> None:
    world = World(tmp_path)
    world.task.run(local(MON + timedelta(days=1), 0, 5))
    assert world.rows()[0]["training_streak_after"] is None


def test_the_effect_line_names_the_milestone(tmp_path) -> None:
    from effects.service import EffectsRecord
    from infrastructure.database import Database as CoreDatabase
    from tests.migrated import apply_all_migrations
    core = CoreDatabase(tmp_path / "e.db")
    apply_all_migrations(core)
    rec = EffectsRecord(core, user_id="me")
    at = local(MON, 0, 5)
    for n, p in enumerate([{"training_streak": 5, "milestone_bonus": "0.25"}, {"training_streak": 3, "milestone_bonus": None}]):
        event = SimpleNamespace(id=f"d{n}", payload={"local_date": f"2026-10-1{n + 2}", "clean": True, "streak": 9, "tokens_earned": 0, **p},
                                occurred_at=at + timedelta(seconds=n))
        with core.transaction() as tx:
            rec.consumers()["daily_evaluation.completed"](tx, event)
    rec.tick(at + timedelta(minutes=10))
    with core.transaction() as tx:
        texts = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications ORDER BY text")]
    assert "milestone: 5 clean days with training (+0.25 toward a token)" in texts[0]
    assert "training streak 3 days (next milestone at 5)" in texts[1]
