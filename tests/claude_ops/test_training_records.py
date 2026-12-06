"""Owner, 2026-12-06 ("Make the system know about this workout and change everything that would change the behavioral long term"): the PC
slept through 22 Nov's upper day, so the bot skipped it for no free time and never saw the workout his app recorded. Claude files the sets
for when they were done (`training-log`) and counts the session (`training-credit`)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from claude_ops.service import COMMANDS, enqueue, get_recent_commands
from obedience.service import CLAUDE_CREDITABLE, credit_training

NOW = datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)
NOV22 = datetime(2026, 11, 22, 12, 50, tzinfo=timezone.utc)


def _plan(tmp_path):
    from tests.training.test_training import plan
    return plan(tmp_path)


def _logs(p, key):
    with p._core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT logged_at, weight, reps, raised_to FROM training_logs WHERE exercise = ? ORDER BY logged_at", (key,))]


class TestFiledSets:
    def test_filed_for_when_they_were_done_and_the_weight_follows(self, tmp_path) -> None:
        p = _plan(tmp_path)
        done = p.log_past(NOV22, "bench 75 5,4", reason="his app, 22 Nov", now=NOW)
        assert done is not None and "now 75" in done
        [row] = _logs(p, "bench")
        assert row["logged_at"].startswith("2026-11-22T12:50") and row["reps"] == "5,4" and row["raised_to"] is None
        assert p.log_past(NOV22, "squat 95 10,12,10", reason="r", now=NOW) is not None
        assert p.weight("squat") == 97.5                                         # every set at the top of 8-10: +2.5

    def test_a_newer_log_keeps_its_weight(self, tmp_path) -> None:
        p = _plan(tmp_path)
        p.log("wearer", "log triceps 22 12,12", NOW - timedelta(hours=1))
        assert p.weight("triceps") == 26
        p.log_past(NOV22, "triceps 18 10,10", reason="r", now=NOW)
        assert p.weight("triceps") == 26 and len(_logs(p, "triceps")) == 2

    def test_added_weight_other_exercises_and_nothing_unclear_or_in_the_future(self, tmp_path) -> None:
        p = _plan(tmp_path)
        assert "now 15" in p.log_past(NOV22, "pullups +15 7,6,5", reason="r", now=NOW)        # the plate he pulls up with
        assert "now 18" in p.log_past(NOV22, "pec deck 18 8", reason="r", now=NOW)           # his own addition to the plan
        assert "not in the plan" in p.log_past(NOV22, "dips 10,8", reason="r", now=NOW)        # kept in his history
        assert "60 x 10,10; 75 x 5,4" in p.log_past(NOV22, "bench 60x10 75x5 75x4 60x10", reason="r", now=NOW)
        assert p.weight("bench") == 75
        assert p.log_past(NOV22, "bench 5,4", reason="r", now=NOW) is None             # the bar needs a weight
        assert p.log_past(NOV22, "bench", reason="r", now=NOW) is None
        assert p.log_past(NOW + timedelta(minutes=1), "bench 75 5,4", reason="r", now=NOW) is None


def _task(w, *, status, outcome, day="2026-11-22"):
    with w.core.raw_connection() as conn:
        conn.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, outcome, created_at, slot) "
                     "VALUES (?, 'wearer', ?, 'training:upper', 'Workout done.', ?, ?, ?, ?, 0)",
                     (f"t-{day}-{status}", day, NOV22.isoformat(), status, outcome, NOV22.isoformat()))
        conn.commit()


def _state(w):
    with w.core.transaction() as tx:
        return [(r["status"], r["outcome"], r["review_status"]) for r in tx.fetch_all("SELECT status, outcome, review_status FROM obedience_tasks")]


class TestCountedSession:
    def test_claude_counts_a_session_skipped_for_no_free_time(self, tmp_path) -> None:
        from tests.obedience.test_obedience import World
        w = World(tmp_path)
        _task(w, status="skipped", outcome="no_free_slot")
        assert not credit_training(w.core, "wearer", "2026-11-22", NOW)                  # the owner's command: exemptions only
        assert credit_training(w.core, "wearer", "2026-11-22", NOW, creditable=CLAUDE_CREDITABLE, by="claude_credit", reason="r")
        assert _state(w) == [("passed", "verified", "claude_credit")]

    def test_never_a_missed_one(self, tmp_path) -> None:
        from tests.obedience.test_obedience import World
        w = World(tmp_path)
        _task(w, status="failed", outcome="missed")
        assert not credit_training(w.core, "wearer", "2026-11-22", NOW, creditable=CLAUDE_CREDITABLE, by="claude_credit")


def test_the_commands_through_the_bot_and_the_credit_is_reviewed(tmp_path) -> None:
    from system.claude_ops_wiring import build_claude_ops
    from tests.obedience.test_obedience import World
    w = World(tmp_path / "w")
    w.tasks.training = _plan(tmp_path / "p")
    _task(w, status="skipped", outcome="no_free_slot")
    assert not COMMANDS["training-log"].clears and COMMANDS["training-credit"].clears
    reviews = []
    ops = build_claude_ops(w.core, owner_user_id="wearer", obedience=w.tasks)
    ops._review = lambda c, d, n: reviews.append(c)
    enqueue(w.core, command="training-log", args={"at": "2026-11-22T13:50+01:00", "line": "incline 20 10,8"}, reason="his app", now=NOW)
    enqueue(w.core, command="training-log", args={"at": "2026-11-22T13:50", "line": "incline 20 10,8"}, reason="r", now=NOW + timedelta(seconds=1))
    enqueue(w.core, command="training-credit", args={"date": "2026-11-22"}, reason="his app", now=NOW + timedelta(seconds=2))
    assert ops.run_pending(NOW + timedelta(minutes=1)) == 3
    got = [(r["command"], r["status"]) for r in sorted(get_recent_commands(w.core), key=lambda r: r["created_at"])]
    assert got == [("training-log", "done"), ("training-log", "refused"), ("training-credit", "done")]
    assert reviews == ["training-credit"] and _state(w) == [("passed", "verified", "claude_credit")]
