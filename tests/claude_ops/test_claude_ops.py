"""Owner, 2026-12-01 ("Make yourself tools to control and correct things in the system ... something like an api"): Claude's queued commands."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from claude_ops.service import COMMANDS, ClaudeOps, CommandRefused, enqueue, get_recent_commands
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)


def test_unknown_commands_and_missing_arguments_are_refused_before_queueing(core) -> None:  # noqa: F811
    with pytest.raises(ValueError):
        enqueue(core, command="unlock", args={}, reason="x", now=NOW)
    with pytest.raises(ValueError):
        enqueue(core, command="task-excuse", args={"task_id": "t"}, reason="x", now=NOW)
    with pytest.raises(ValueError):
        enqueue(core, command="note", args={"text": "hi"}, reason=" ", now=NOW)
    assert get_recent_commands(core) == []
    assert not any(name in COMMANDS for name in ("unlock", "add-time", "remove-time"))       # never a lock's time or an unlock


def test_the_bot_runs_each_command_once_and_reviews_the_ones_that_clear(core) -> None:  # noqa: F811
    seen, reviews = [], []

    def excuse(args, reason, now):
        seen.append(args)
        return "cancelled"

    def refuse(args, reason, now):
        raise CommandRefused("no open finding with that id")

    ops = ClaudeOps(core, handlers={"task-excuse": excuse, "finding-clear": refuse, "note": lambda a, r, n: 1 / 0},
                    review=lambda c, d, n: reviews.append(c))
    enqueue(core, command="task-excuse", args={"task_id": "t1", "outcome": "plans"}, reason="delivered late by a bug", now=NOW)
    enqueue(core, command="finding-clear", args={"signal_id": "s"}, reason="r", now=NOW + timedelta(seconds=1))
    enqueue(core, command="note", args={"text": "hi"}, reason="r", now=NOW + timedelta(seconds=2))
    enqueue(core, command="penalty-window-end", args={}, reason="r", now=NOW + timedelta(seconds=3))   # no handler in this bot
    assert ops.run_pending(NOW + timedelta(minutes=1)) == 4
    assert ops.run_pending(NOW + timedelta(minutes=2)) == 0                                      # once
    got = {r["command"]: (r["status"], r["result"]) for r in get_recent_commands(core)}
    assert got["task-excuse"] == ("done", "cancelled") and got["finding-clear"][0] == "refused"
    assert got["note"][0] == "failed" and got["penalty-window-end"][0] == "refused"
    assert seen == [{"task_id": "t1", "outcome": "plans"}] and reviews == ["task-excuse"]


def test_the_cli_queues_only_with_yes_and_lists_the_commands(core, monkeypatch) -> None:  # noqa: F811
    import io
    from types import SimpleNamespace

    import cli.main as m
    monkeypatch.setattr(m, "_owner_core", lambda args, out: (SimpleNamespace(owner_user_id="owner"), core))
    out = io.StringIO()
    base = dict(owner_id="owner", claude_command="run", name="training-makeup", reason="moved for his Tuesday", limit=20)
    args = ["date=2026-12-02", "session=legs_b", "origin=2026-11-28"]
    assert m.run_claude(SimpleNamespace(**base, arg=args, yes=False), out=out, now=lambda: NOW) == 3
    assert m.run_claude(SimpleNamespace(**base, arg=["date"], yes=True), out=out, now=lambda: NOW) == 3
    assert m.run_claude(SimpleNamespace(**base, arg=args, yes=True), out=out, now=lambda: NOW) == 0
    assert [r["command"] for r in get_recent_commands(core)] == ["training-makeup"]
    assert m.run_claude(SimpleNamespace(**{**base, "claude_command": "help"}, arg=None, yes=False), out=out, now=lambda: NOW) == 0


def test_a_make_up_can_be_set_on_a_free_day_but_never_on_a_busy_one(tmp_path) -> None:
    from tests.training.test_training import plan
    p = plan(tmp_path, busy=(1,))
    assert not p.set_makeup(date(2026, 12, 1), "legs_b", "2026-11-28", reason="r", now=NOW)        # Tuesday
    assert not p.set_makeup(date(2026, 12, 2), "upper_short", "2026-11-28", reason="r", now=NOW)   # never a short session
    assert p.set_makeup(date(2026, 12, 2), "legs_b", "2026-11-28", reason="r", now=NOW)
    assert not p.set_makeup(date(2026, 12, 2), "legs_b", "2026-11-28", reason="r", now=NOW)        # the day has one now
