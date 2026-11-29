"""Owner, 2026-11-29: "you will build a manual termination ... and then you will get me out of it". The window ends now, its freezes close,
and `penalty_window.completed` goes out as for a countdown (the hold lifts). Owner-only CLI, --yes. No network."""

from __future__ import annotations

import io
from datetime import timedelta

from rules_engine.penalty_hold import PenaltyHold
from system.penalty_policy import make_penalty_engine
from tests.system.test_penalty_pipeline import NOW, World


def test_terminate_ends_the_window_and_lifts_the_hold(tmp_path) -> None:
    w = World(tmp_path)
    window = w.open_window()
    assert window is not None and PenaltyHold(w.core).is_active()
    engine = make_penalty_engine(w.core)
    engine.freeze(window.id, __import__("penalty_engine.models", fromlist=["FreezeReason"]).FreezeReason.EMERGENCY_OVERRIDE, now=NOW + timedelta(minutes=5))
    assert engine.terminate(reason="test", now=NOW + timedelta(minutes=10)) == window.id
    assert w.window() is None
    row = w.q("SELECT status, resolution_method FROM penalty_windows")[0]
    assert row == {"status": "completed", "resolution_method": "manual_termination"}
    assert w.q("SELECT ended_at IS NULL AS open FROM freeze_periods") == [{"open": 0}]
    w.cycle(NOW + timedelta(minutes=11))                                  # the outbox delivers penalty_window.completed
    assert not PenaltyHold(w.core).is_active()
    assert engine.terminate(reason="again", now=NOW + timedelta(minutes=12)) is None


def test_the_cli_is_owner_only_and_needs_yes(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    import cli.main as m
    w = World(tmp_path)
    w.open_window()
    monkeypatch.setattr(m, "_owner_core", lambda args, out: (SimpleNamespace(db_path=w.core.db_path), w.core)
                        if args.owner_id == "owner" else (print("Refused: --owner-id must match OWNER_USER_ID.", file=out) or (None, None)))
    out = io.StringIO()
    args = SimpleNamespace(owner_id="someone", reason="r", yes=True)
    assert m.run_penalty_window_end(args, out=out, now=lambda: NOW) == 3 and w.window() is not None
    assert m.run_penalty_window_end(SimpleNamespace(owner_id="owner", reason="r", yes=False), out=out, now=lambda: NOW) == 3
    assert m.run_penalty_window_end(SimpleNamespace(owner_id="owner", reason="r", yes=True), out=out, now=lambda: NOW + timedelta(hours=1)) == 0
    assert w.window() is None and "manual termination" in out.getvalue()
