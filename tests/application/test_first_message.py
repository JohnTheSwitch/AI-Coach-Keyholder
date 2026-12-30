"""D326 (owner, 2026-12-30): the message she writes first speaks only of what is recent. Invented wearer and texts; no model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from application.first_message import OPENER_TODAY, Told, get_told, note, wrong_time
from application.service import ApplicationService
from infrastructure.database import Database, apply_transition
from infrastructure.time_format import iso
from tests.migrated import apply_all_migrations

NOW = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)


def clock(at):
    return at.strftime("%d %b %H:%M")


def ago(hours, text):
    return NOW - timedelta(hours=hours), text


OLD = Told([ago(12, "How many lines do I owe?")], [ago(120, "My cousins are visiting for the weekend and we go skating")])


@pytest.mark.parametrize("draft, told, wrong", [
    ("How was the visit of your cousins yesterday, pet?", OLD, True), ("Did you enjoy skating?", OLD, True), ("What are you up to today?", OLD, False),
    ("How was yesterday?", OLD, True),
    ("How was the pottery class yesterday?", Told([ago(16, "Off to my pottery class now")], []), False),
    ("How was the pottery class yesterday?", Told([ago(40, "Off to my pottery class now")], []), True),
    ("How was the pottery class?", Told([ago(40, "Off to my pottery class now")], []), False),
    ("How are the cousins?", Told([ago(5, "The cousins stayed another day")], OLD.old), False)])
def test_what_is_long_over(draft, told, wrong) -> None:
    assert wrong_time(draft, told, NOW, clock) is wrong


def test_the_note_carries_the_times() -> None:
    said = note(Told([ago(16, "Off to my pottery class now")], []), NOW, clock)
    assert "19 Nov 18:00 (16 hours ago)" in said and "20 Nov 10:00 now" in said
    assert OPENER_TODAY in note(Told([], OLD.old), NOW, clock) and "cousins" not in note(OLD, NOW, clock)


def test_a_stale_draft_is_written_again_or_not_sent(tmp_path) -> None:
    core = Database(tmp_path / "t.db")
    apply_all_migrations(core)
    apply_transition(core, write=lambda tx, _s: [tx.execute("INSERT INTO conversation_messages (id, created_at, role, content) VALUES (?, ?, 'user', ?)", (str(i), iso(at), text))
                                                 for i, (at, text) in enumerate(OLD.old + OLD.recent)])
    assert get_told(core, NOW) == OLD
    seen = []

    def write(*drafts):
        left = list(drafts)

        def generate(**kw):
            seen.append(kw["extra_system_context"])
            return SimpleNamespace(text=left.pop(0))
        s = SimpleNamespace(_conversation_engine=SimpleNamespace(generate_response=generate), _opened={}, _core=core, held_lock_clock=clock,
                            onboarding_service=SimpleNamespace(is_complete=lambda p: True,
                                                               get_or_create_preferences=lambda u, now: (SimpleNamespace(identity_id="x"), False)))
        return ApplicationService.write_first(s, "u", NOW)

    stale = "How did the visit of your cousins go yesterday?"
    assert write(stale, "What are you up to today?") == "What are you up to today?"
    assert "cousins" not in seen[0]
    assert write(stale, stale, stale) is None
