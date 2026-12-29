"""D224 (owner, 2026-12-17: "Take all of the rights listed"): Claude sets tasks, raises findings and moves release progress."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from claude_ops.service import COMMANDS, CommandRefused
from obedience.service import CLAUDE_KEY, CLAUDE_SLOT
from system.claude_ops_wiring import build_claude_ops
from tests.notifications.test_queue import core  # noqa: F401  (fixture)
from tests.obedience.test_obedience import MORNING, World


def _row(w, row_id):
    with w.core.transaction() as tx:
        return dict(tx.fetch_one("SELECT * FROM obedience_tasks WHERE id = ?", (row_id,)))


def test_a_task_claude_sets_goes_to_chaster_at_its_time_and_counts(tmp_path) -> None:
    w = World(tmp_path)
    at = MORNING + timedelta(hours=2)
    w.tasks.task_free_weekdays = frozenset({(MORNING + timedelta(days=2)).weekday()})
    assert w.tasks.plan_claude_task(MORNING.date() + timedelta(days=2), "Not today.", at, reason="r", now=MORNING) is None  # D272: task-free day
    row_id = w.tasks.plan_claude_task(MORNING.date(), "30 push-ups.  Photo of the floor only.", at, reason="dodged two workouts", now=MORNING)
    assert row_id and w.tasks.plan_claude_task(MORNING.date(), "Another.", at, reason="r", now=MORNING) is None     # one a day
    assert w.tasks.plan_claude_task(MORNING.date() + timedelta(days=1), "  ", at, reason="r", now=MORNING) is None  # never empty
    row = _row(w, row_id)
    assert row["slot"] == CLAUDE_SLOT and row["catalog_key"] == CLAUDE_KEY and row["text"] == "30 push-ups. Photo of the floor only."
    w.slot = True                                                     # the day's own task keeps Chaster's one slot until it is done
    w.tasks.tick(at - timedelta(minutes=1))
    assert _row(w, row_id)["status"] == "planned"
    w.slot = False
    w.tasks._start(_row(w, row_id), at)
    assert _row(w, row_id)["status"] == "assigned" and any("push-ups" in a for a in w.chaster.assigned)
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT text FROM notifications WHERE dedupe_key = ?", (f"obedience:task:{row_id}",))
        event = tx.fetch_one("SELECT 1 FROM domain_events WHERE event_type = 'obedience.claude_task_planned'")
    assert "Your task from Claude is in Chaster now" in note["text"] and event is not None


def test_the_commands_exist_and_never_touch_lock_time() -> None:
    assert {"task-assign", "finding-raise", "token-adjust"} <= set(COMMANDS)
    assert all("unlock" not in c and "time" not in c for c in COMMANDS)


def test_task_assign_needs_a_time_with_its_offset(core) -> None:  # noqa: F811
    seen = []
    obedience = SimpleNamespace(EXCUSES=(), plan_claude_task=lambda day, text, at, reason, now: seen.append((day, text, at)) or "row1")
    ops = build_claude_ops(core, owner_user_id="owner", obedience=obedience)
    handler = ops._handlers["task-assign"]
    with pytest.raises(CommandRefused):
        handler({"date": "2026-11-16", "at": "2026-11-16T17:00", "text": "x"}, "r", MORNING)
    assert handler({"date": "2026-11-16", "at": "2026-11-16T17:00+01:00", "text": "Plank."}, "r", MORNING).startswith("task row1")
    assert seen and seen[0][1] == "Plank."


def test_a_finding_claude_raises_asks_him_and_goes_the_usual_way(core) -> None:  # noqa: F811
    raised = []
    signals = SimpleNamespace(raise_signal=lambda **k: raised.append(k) or True)
    ops = build_claude_ops(core, owner_user_id="owner", signals=signals)
    handler = ops._handlers["finding-raise"]
    with pytest.raises(CommandRefused):
        handler({"kind": "tampering", "detail": "d", "facts": "f"}, "r", MORNING)        # only the listed kinds
    with pytest.raises(CommandRefused):
        handler({"kind": "contradiction", "detail": "d", "facts": " "}, "r", MORNING)    # never without the evidence
    handler({"kind": "contradiction", "detail": "You said the workout was done; no log exists.", "facts": "no sets logged that day"}, "r", MORNING)
    k = raised[0]
    assert k["trust_domain"] == "honesty" and k["kind"].value == "contradiction" and k["wearer_text"].startswith("Claude noticed")
    assert k["facts"].startswith("Raised by Claude:") and k["subject_id"].startswith("claude:raise:")


def test_claude_moves_release_progress_one_token_at_a_time(core) -> None:  # noqa: F811
    from release_engine.ledger import balance
    ops = build_claude_ops(core, owner_user_id="owner", tokens=True)
    handler = ops._handlers["token-adjust"]
    for bad in ("2", "0", "+5", "x"):
        with pytest.raises(CommandRefused):
            handler({"delta": bad}, "r", MORNING)
    handler({"delta": "+1"}, "trained every planned day this week", MORNING)
    handler({"delta": "-1"}, "lied about a workout", MORNING)
    handler({"delta": "-1"}, "lied again", MORNING)
    with core.transaction() as tx:
        assert balance(tx, "owner") == -1
        assert tx.fetch_one("SELECT COUNT(*) AS n FROM domain_events WHERE event_type = 'release_engine.tokens_adjusted'")["n"] == 3
    assert "token-adjust" not in build_claude_ops(core, owner_user_id="owner")._handlers      # only where the bot wires it


def test_a_shown_workout_is_half_of_the_next_pair_once(core) -> None:  # noqa: F811
    """D319 (owner, 2026-12-29): an upper-body workout and a day of skiing done before the lock count for its first token, without points."""
    ops = build_claude_ops(core, owner_user_id="owner", tokens=True)
    handler, day = ops._handlers["workout-credit"], MORNING.date()
    assert "full upper body" in handler({"kind": "upper", "date": day.isoformat()}, "shown", MORNING)
    assert "full leg" in handler({"kind": "legs", "date": (day - timedelta(days=1)).isoformat()}, "skiing, 4 hours", MORNING)
    for args in ({"kind": "legs", "date": day.isoformat()}, {"kind": "short", "date": day.isoformat()},
                 {"kind": "upper", "date": (day + timedelta(days=1)).isoformat()}, {"kind": "upper", "date": (day - timedelta(days=15)).isoformat()}):
        with pytest.raises(CommandRefused):
            handler(args, "r", MORNING)
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT kind, amount, token_day FROM token_workouts WHERE user_id = 'owner' ORDER BY kind")
    assert [tuple(r) for r in rows] == [("legs", "0", None), ("upper", "0", None)]
    from release_engine.token_workouts import TokenWorkouts
    rule = TokenWorkouts(core, user_id="owner", local=lambda at: at, sessions=lambda a, b: [], last_release=lambda: ("r", MORNING + timedelta(days=1)),
                         relocked_since=lambda at: MORNING + timedelta(days=2))
    rule.arm(MORNING)
    assert rule.start_if_relocked(MORNING + timedelta(days=2))
    counted = rule.for_day(day + timedelta(days=3))
    assert counted.missing == () and counted.waits_for is None and counted.points == 0
    with core.transaction() as tx:
        rule.record_in_transaction(tx, day + timedelta(days=3), counted, token=True)
    assert rule.for_day(day + timedelta(days=4)).missing == ("upper", "legs")                  # one pair, one token


def test_the_token_price_goes_back_to_its_start_and_stays_there(core) -> None:  # noqa: F811
    from decimal import Decimal
    from release_engine.conditioning import FACTOR_START, ConditioningPreferences, ProgressiveConditioning
    with core.transaction() as tx:
        tx.execute("INSERT INTO training_state (user_id, factor, updated_at) VALUES ('owner', '1.150', 'x'), ('other', '1.100', 'x')")
    build_claude_ops(core, owner_user_id="owner", tokens=True)._handlers["token-price-reset"]({}, "his word", MORNING)
    conditioning = ProgressiveConditioning(core.db_path, core=core)
    assert conditioning.factor("owner") == FACTOR_START and conditioning.factor("other") == Decimal("1.100")
    prefs = ConditioningPreferences(core.db_path, core=core)
    assert not prefs.is_enabled("owner") and prefs.is_enabled("other")
