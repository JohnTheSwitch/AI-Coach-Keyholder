"""Owner, 2026-12-06 ("I don't want an obedience task today, I have a workout"; chose "Workout is today's task", the upper body owed from
Saturday): on a busy Sunday whose task was the alone question, Claude's `training-today` makes the owed make-up today's task."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, timedelta, timezone

from claude_ops.service import COMMANDS, enqueue, get_recent_commands

SAT, SUN, THU = date(2026, 12, 5), date(2026, 12, 6), date(2026, 12, 10)
NOW = datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc)


def _world(tmp_path):
    from tests.obedience.test_obedience import World
    from tests.training.test_training import _his_plan
    outcomes = {SAT.isoformat(): {"status": "cancelled", "outcome": "plans"}}
    p = _his_plan(tmp_path / "p", outcomes)
    p.day_task(SAT)                                                   # Saturday's upper day, taken off for plans
    w = World(tmp_path / "w")
    w.tasks._ports = dataclasses.replace(w.tasks._ports, training=p.day_task)
    w.tasks.training = p
    w.tasks._plan(datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc))
    assert w.row()["catalog_key"] == "ask"                            # a busy Sunday: the erotic task
    w.tasks.tick(w.due())
    assert w.row()["status"] == "asking"
    return w, p, outcomes


def _run(w, args, at=NOW):
    from system.claude_ops_wiring import build_claude_ops
    reviews = []
    ops = build_claude_ops(w.core, owner_user_id="wearer", obedience=w.tasks)
    ops._review = lambda c, d, n: reviews.append(c)
    enqueue(w.core, command="training-today", args=args, reason="his workout today", now=at)
    ops.run_pending(at + timedelta(seconds=30))
    [cmd] = [r for r in get_recent_commands(w.core) if r["command"] == "training-today"]
    return cmd, reviews


def test_the_alone_question_becomes_the_owed_upper_session(tmp_path) -> None:
    w, p, outcomes = _world(tmp_path)
    cmd, reviews = _run(w, {"session": "upper", "origin": "2026-12-05"})
    assert cmd["status"] == "done" and COMMANDS["training-today"].clears and reviews == ["training-today"]
    row = w.row()
    assert row["catalog_key"] == "training:upper" and row["status"] == "planned" and row["asked_at"] is None
    assert "Make-up for the session of Sat 05 Dec" in row["details"] and "Pec deck fly" in row["details"]
    assert "withdrawn" in w.tasks.press(user_id="wearer", row_id=row["id"], action="alone", now=NOW)   # a late tap on the old question
    assert w.row()["catalog_key"] == "training:upper"
    outcomes[SUN.isoformat()] = {"status": "assigned", "outcome": None}
    assert p._makeup_for(THU) is None                                 # no second upper make-up on Thursday
    assert p.makeup_origin(SUN) == SAT.isoformat()


def test_never_once_he_answered(tmp_path) -> None:
    w, _p, _o = _world(tmp_path)
    with w.core.raw_connection() as conn:
        conn.execute("UPDATE obedience_tasks SET mode = 'alone'")
        conn.commit()
    cmd, reviews = _run(w, {"session": "upper", "origin": "2026-12-05"})
    assert cmd["status"] == "refused" and reviews == [] and w.row()["catalog_key"] == "ask"


def test_only_a_full_session(tmp_path) -> None:
    w, _p, _o = _world(tmp_path)
    cmd, _r = _run(w, {"session": "upper_short", "origin": "2026-12-05"})
    assert cmd["status"] == "refused" and w.row()["status"] == "asking"
