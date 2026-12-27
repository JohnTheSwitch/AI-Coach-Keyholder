"""D255 (owner, 2026-12-20, idea 11): while he is unlocked only the training keeps going; the penalty window waits; it ends at relock."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from infrastructure.database import Database as CoreDatabase
from penalty_engine.models import FreezeReason
from tests.migrated import apply_all_migrations
from training_only.service import SETTLE, TrainingOnly, get_training_only_running

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
ME = "u-owner"


@pytest.fixture
def fx(tmp_path):
    core = CoreDatabase(tmp_path / "t.db")
    apply_all_migrations(core)
    state = {"unlocked": False, "on": True, "frozen": [], "resumed": []}
    mode = TrainingOnly(core, user_id=ME, unlocked=lambda now: state["unlocked"], enabled=lambda: state["on"],
                        freeze=lambda now: state["frozen"].append(now) or "w1",
                        resume=lambda wid, now: state["resumed"].append(wid), sessions_between=lambda a, b: (2, 1))
    return core, mode, state


def texts(core):
    with core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications ORDER BY created_at")]


def test_it_starts_after_the_settle_time_and_ends_at_relock(fx) -> None:
    core, mode, state = fx
    assert mode.tick(T0) is None
    state["unlocked"] = True
    assert mode.tick(T0) is None and mode.tick(T0 + SETTLE - timedelta(minutes=1)) is None          # a quick lock swap isn't a mode change
    assert mode.tick(T0 + SETTLE) == "started" and get_training_only_running(core, ME) and state["frozen"]
    assert mode.tick(T0 + SETTLE + timedelta(minutes=5)) is None                                    # once
    state["unlocked"] = False
    assert mode.tick(T0 + timedelta(days=2)) == "ended" and not get_training_only_running(core, ME) and state["resumed"] == ["w1"]
    assert texts(core) == ["Locked again: everything runs as before. While you were unlocked you did 1 workout."]      # D310: nothing at the start


def test_switched_off_it_never_starts(fx) -> None:
    core, mode, state = fx
    state["unlocked"], state["on"] = True, False
    mode.tick(T0)
    assert mode.tick(T0 + SETTLE) is None and not get_training_only_running(core, ME)


def test_the_new_freeze_reason_is_allowed_by_the_schema(tmp_path) -> None:
    core = CoreDatabase(tmp_path / "f.db")
    apply_all_migrations(core)
    with core.transaction() as tx:
        cols = [r["name"] for r in tx.fetch_all("PRAGMA table_info(freeze_periods)")]
        idx = {r["name"] for r in tx.fetch_all("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'freeze_periods'")}
    assert "end_reason" in cols and "idx_freeze_periods_one_open_intimacy_auth" in idx and FreezeReason.TRAINING_ONLY == "training_only"


def test_a_session_comes_in_a_dm_a_screenshot_verifies_it_and_a_miss_costs_nothing(tmp_path) -> None:
    import dataclasses
    from types import SimpleNamespace
    from tests.obedience.test_obedience import MORNING, World
    session = SimpleNamespace(key="training:upper", text="Workout done: Upper body. Photo of the gym only.", details="**Upper body**")
    for n, verify in enumerate((True, False)):
        w = World(tmp_path / str(n))
        raised = []
        w.tasks._ports = dataclasses.replace(w.tasks._ports, training=lambda day: session, lock_id=lambda now: None,
                                             raise_failure=lambda row, reason, now: raised.append(reason))
        w.tasks.unlocked_training = lambda now: True
        w.tasks.tick(MORNING)
        w.tasks.tick(w.due() + timedelta(minutes=1))
        row = w.row()
        assert row["status"] == "assigned" and row["lock_id"] is None and row["task_id"] is None
        with w.core.transaction() as tx:
            assert any("training-only mode" in r["text"] for r in tx.fetch_all("SELECT text FROM notifications"))
        if verify:
            assert w.tasks.screenshot_proof(row["local_date"], w.due() + timedelta(hours=1))[0] == "passed"
        else:
            w.tasks.tick(MORNING.replace(hour=23, minute=59))
            assert (w.row()["status"], w.row()["outcome"]) == ("skipped", "missed_unlocked") and raised == []


def test_the_real_penalty_engine_freezes_and_resumes_for_training_only(tmp_path) -> None:
    from penalty_engine.models import PenaltyWindowStatus
    from system.penalty_policy import make_penalty_engine
    core = CoreDatabase(tmp_path / "p.db")
    apply_all_migrations(core)
    pen = make_penalty_engine(core)
    with core.transaction() as tx:
        tx.execute("INSERT INTO penalty_windows (id, status, base_duration_hours, extensions_hours, accumulated_active_hours, "
                   "active_period_started_at, created_at) VALUES ('w1', 'active', 24, 0, 0, ?, ?)", (T0.isoformat(), T0.isoformat()))
    pen.freeze("w1", FreezeReason.TRAINING_ONLY, now=T0 + timedelta(hours=2))
    assert pen.get_active_or_frozen_penalty_window().status == PenaltyWindowStatus.FROZEN
    pen.resume("w1", FreezeReason.TRAINING_ONLY, now=T0 + timedelta(hours=30))
    window = pen.get_active_or_frozen_penalty_window()
    assert window.status == PenaltyWindowStatus.ACTIVE and abs(window.accumulated_active_hours - 2.0) < 1e-6


# ---------------------------------------------------------------- D310: "Let me be when I'm unlocked"

def unlock(core, user=ME) -> None:
    from infrastructure.database import apply_transition
    apply_transition(core, write=lambda tx, _s: tx.execute(
        "INSERT INTO training_only_periods (id, user_id, started_at) VALUES ('p1', ?, ?)", (user, T0.isoformat())))


def relock(core) -> None:
    from infrastructure.database import apply_transition
    apply_transition(core, write=lambda tx, _s: tx.execute("UPDATE training_only_periods SET ended_at = ?", (T0.isoformat(),)))


def test_unlocked_nothing_it_starts_itself_is_sent_or_kept_for_later(tmp_path) -> None:
    from notifications.queue import LEFT_OUT_WHILE_UNLOCKED, NotificationQueue
    core = CoreDatabase(tmp_path / "q.db")
    apply_all_migrations(core)
    queue = NotificationQueue(core=core)
    unlock(core)
    for kind in sorted(LEFT_OUT_WHILE_UNLOCKED):
        assert not queue.enqueue(user_id=ME, kind=kind, dedupe_key=f"{kind}:1", text="hello", now=T0, immediate=True)
    for kind in ("settings", "infraction_wearer", "owner_lock", "wearer", "keyholder_inbox"):          # answers, open questions, other wearers
        assert queue.enqueue(user_id=ME, kind=kind, dedupe_key=f"{kind}:1", text="hello", now=T0)
    assert queue.enqueue(user_id="u-other", kind="weekly_review", dedupe_key="other:1", text="hello", now=T0)
    relock(core)
    assert len(texts(core)) == 6
    assert queue.enqueue(user_id=ME, kind="weekly_review", dedupe_key="weekly:2", text="hello", now=T0)


def test_a_note_from_claude_is_refused_unless_it_is_about_another_wearer(tmp_path, monkeypatch) -> None:
    import io
    from types import SimpleNamespace
    import cli.main as m
    core = CoreDatabase(tmp_path / "n.db")
    apply_all_migrations(core)
    unlock(core)
    monkeypatch.setattr(m, "_owner_core", lambda args, out: (SimpleNamespace(owner_user_id=ME), core))
    out = io.StringIO()
    note = dict(owner_id=ME, text="Train tomorrow.", yes=True)
    assert m.run_claude_note(SimpleNamespace(**note), out=out, now=lambda: T0) == 3 and "unlocked" in out.getvalue() and texts(core) == []
    assert m.run_claude_note(SimpleNamespace(**{**note, "text": "A new wearer waits for you."}, about_wearer=True), out=out, now=lambda: T0) == 0
    assert texts(core) == ["A new wearer waits for you."]


def test_a_health_break_does_not_ask_or_run_out_while_unlocked(tmp_path) -> None:
    from health_break.service import ASK_BEFORE, LENGTH, HealthBreak, get_health_break
    core = CoreDatabase(tmp_path / "h.db")
    apply_all_migrations(core)
    hb = HealthBreak(core, user_id=ME)
    hb.start("knee", reason="test", now=T0)
    unlock(core)
    before = texts(core)
    at = T0
    while at < T0 + LENGTH + timedelta(days=3):
        at += timedelta(hours=6)
        hb.tick(at)
    assert texts(core) == before and get_health_break(core, ME, at) is not None
    relock(core)
    hb.tick(at + ASK_BEFORE)
    assert len(texts(core)) == len(before) + 1 and "still hurt" in texts(core)[-1]
