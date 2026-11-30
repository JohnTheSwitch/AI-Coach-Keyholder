"""Owner, 2026-11-30: a clean opening is worth more on a lower break tier; an overrun of 5 minutes or less is its own warning-only rule."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from penalty_engine.repository import WARNING_ONLY_RULE_GROUPS
from trust_manager.checkin_scoring import hygiene_on_time_weight


def test_the_step_follows_the_break_tier() -> None:
    assert [hygiene_on_time_weight(s) for s in (0.40, 0.66, 0.70, 0.84, 0.90)] == [0.06, 0.04, 0.035, 0.035, 0.03]
    assert hygiene_on_time_weight(None) == 0.04


def test_a_short_overrun_is_warning_only_and_a_long_one_is_misuse() -> None:
    from infractions.wiring import overrun_signal
    raised = []

    class Signals:
        def raise_in_transaction(self, tx, **kw):
            raised.append(kw)
            return True

    raise_overrun = overrun_signal(Signals(), trust_domain="hygiene")
    expires = datetime(2026, 11, 30, 20, 20, tzinfo=timezone.utc)
    row = {"id": "e1", "user_id": "u", "kind": "hygiene", "expires_at": expires.isoformat()}
    raise_overrun(None, row, expires + timedelta(minutes=3, seconds=41), expires)
    raise_overrun(None, {**row, "id": "e2"}, expires + timedelta(minutes=6), expires)
    assert [r["rule_group"] for r in raised] == ["HYGIENE_LATE_SHORT", None]
    assert "HYGIENE_LATE_SHORT" in WARNING_ONLY_RULE_GROUPS
