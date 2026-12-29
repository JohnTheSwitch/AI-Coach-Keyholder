"""D317 (owner, 2026-12-29): the workout pair per token (D273) is off, also when it had already started."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from system import composition


def test_the_rule_is_off() -> None:
    assert composition.TOKEN_WORKOUT_RULE is False


def test_a_rule_that_had_started_changes_nothing_without_the_wiring(tmp_path) -> None:
    from types import SimpleNamespace
    from infrastructure.database import Database
    from tests.migrated import apply_all_migrations
    from system.daily_evaluation import DailyEvaluationTask
    from system.release_token_forecast import clean_rate_in_transaction
    core = Database(tmp_path / "core.db")
    apply_all_migrations(core)
    with core.transaction() as tx:
        tx.execute("INSERT INTO token_workout_rule (user_id, armed_at, release_at, started_at) VALUES ('u', '2026-12-01T00:00:00Z', '2026-12-02T00:00:00Z', '2026-12-03T00:00:00Z')")
        day, trust = date(2026, 12, 10), Decimal("0.9")
        task = SimpleNamespace(workouts=None, _user="u")
        assert DailyEvaluationTask._rate(task, tx, day, trust) == clean_rate_in_transaction(tx, "u", day, trust)
    assert DailyEvaluationTask.get_token_waits_for(task, None) is None
