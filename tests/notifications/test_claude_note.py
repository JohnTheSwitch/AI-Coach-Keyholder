"""Owner, 2026-12-01: Claude's evening review speaks to him through the bot (`cli claude-note`): a message only, owner id and --yes."""

from __future__ import annotations

import io
from types import SimpleNamespace

import cli.main as m
from tests.notifications.test_queue import NOW, core  # noqa: F401  (fixture)
from visuals.style import heading_for


def test_a_note_is_queued_only_with_yes_and_text(core, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(m, "_owner_core", lambda args, out: (SimpleNamespace(owner_user_id="owner"), core))
    out = io.StringIO()
    assert m.run_claude_note(SimpleNamespace(owner_id="owner", text="Legs tomorrow.", yes=False), out=out, now=lambda: NOW) == 3
    assert m.run_claude_note(SimpleNamespace(owner_id="owner", text="  ", yes=True), out=out, now=lambda: NOW) == 3
    assert m.run_claude_note(SimpleNamespace(owner_id="owner", text="Legs tomorrow.", yes=True), out=out, now=lambda: NOW) == 0
    with core.transaction() as tx:
        rows = [dict(r) for r in tx.fetch_all("SELECT kind, text, immediate FROM notifications")]
    assert rows == [{"kind": "claude_coach", "text": "Legs tomorrow.", "immediate": 0}]
    assert heading_for("claude_coach").endswith("From Claude")


def test_a_note_to_another_wearer_goes_to_them_in_her_voice(core, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(m, "_wearer_db", lambda args, out, sources=None: (core, "wearer-2", args.tenant))
    out = io.StringIO()
    args = SimpleNamespace(owner_id="owner", text="Your task is waiting.", yes=True, tenant="tenant_abc")
    assert m.run_claude_note(SimpleNamespace(**{**vars(args), "yes": False}), out=out, now=lambda: NOW) == 3
    assert m.run_claude_note(args, out=out, now=lambda: NOW) == 0
    with core.transaction() as tx:
        rows = [dict(r) for r in tx.fetch_all("SELECT user_id, kind, text FROM notifications")]
    assert rows == [{"user_id": "wearer-2", "kind": "settings", "text": "Your task is waiting."}]
