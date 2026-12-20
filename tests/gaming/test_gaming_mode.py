"""D248 (owner, 2026-12-20): gaming mode keeps the model off the GPU; it ends after 2 hours unless he says he is still playing, and at a restart."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conversation_engine.ollama_adapter import model_paused, set_model_paused
from gaming.service import ASK_BEFORE, SESSION, GamingMode, get_gaming_until, recover_gaming_state
from infrastructure.database import Database as CoreDatabase
from tests.migrated import apply_all_migrations

T0 = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
ME = "u-owner"


@pytest.fixture
def g(tmp_path):
    core = CoreDatabase(tmp_path / "g.db")
    apply_all_migrations(core)
    answered: list = []
    mode = GamingMode(core, user_id=ME, unload=lambda: None, on_end=answered.append)
    mode.answered = answered
    mode.core = core
    return mode


def notices(core) -> list:
    with core.transaction() as tx:
        return tx.fetch_all("SELECT dedupe_key, text, actions_json, immediate FROM notifications ORDER BY created_at, dedupe_key")


def test_gaming_turns_it_on_for_two_hours(g) -> None:
    reply = g.command(ME, "Gaming", T0)
    assert reply is not None and "on until" in reply.text and reply.actions[0].action_id == "gaming:off:now"
    assert get_gaming_until(g.core, T0) == T0 + SESSION and g.is_on(T0 + timedelta(minutes=119))
    assert g.command("someone-else", "gaming", T0) is None and g.command(ME, "I love gaming with friends", T0) is None


def test_it_asks_at_1h45_and_ends_at_2h_without_a_yes(g) -> None:
    g.command(ME, "gaming", T0)
    g.tick(T0 + SESSION - ASK_BEFORE - timedelta(minutes=1))
    assert notices(g.core) == []
    g.tick(T0 + SESSION - ASK_BEFORE)
    g.tick(T0 + SESSION - ASK_BEFORE + timedelta(minutes=1))                         # asked once only
    [ask] = notices(g.core)
    assert "Still playing?" in ask["text"] and "gaming:keep:" in ask["actions_json"] and ask["immediate"] == 1
    g.tick(T0 + SESSION)
    assert not g.is_on(T0 + SESSION) and "ended" in notices(g.core)[-1]["text"]


def test_yes_keeps_it_on_for_another_two_hours(g) -> None:
    g.command(ME, "gaming", T0)
    later = T0 + SESSION - ASK_BEFORE
    g.tick(later)
    assert "until" in g.command(ME, "yes", later + timedelta(minutes=5)).text
    assert get_gaming_until(g.core, later) == later + timedelta(minutes=5) + SESSION
    g.tick(T0 + SESSION + timedelta(minutes=1))
    assert g.is_on(T0 + SESSION + timedelta(minutes=1))


def test_a_plain_yes_before_the_question_is_not_taken(g) -> None:
    g.command(ME, "gaming", T0)
    assert g.command(ME, "yes", T0 + timedelta(minutes=10)) is None                  # it may answer something else
    assert g.command(ME, "still playing", T0 + timedelta(minutes=10)) is not None


def test_gaming_off_and_the_buttons(g) -> None:
    g.command(ME, "gaming", T0)
    assert "off" in g.command(ME, "gaming off", T0 + timedelta(minutes=30)).text and not g.is_on(T0 + timedelta(minutes=30))
    g.command(ME, "gaming", T0 + timedelta(hours=1))
    assert "until" in g.press(user_id=ME, row_id="x", action="keep", now=T0 + timedelta(hours=1, minutes=50)).text
    assert "off" in g.press(user_id=ME, row_id="x", action="off", now=T0 + timedelta(hours=2))
    assert g.press(user_id="other", row_id="x", action="off", now=T0) == "That button isn't for you."


def test_a_restart_ends_it(g) -> None:
    g.command(ME, "gaming", T0)
    assert recover_gaming_state(g.core, T0 + timedelta(minutes=20)) == 1
    assert not g.is_on(T0 + timedelta(minutes=21)) and "restarted" in notices(g.core)[-1]["text"]


def test_the_model_pause_follows_gaming_mode(g) -> None:
    now = [T0]
    set_model_paused(lambda: g.is_on(now[0]))
    try:
        assert model_paused() is False
        g.command(ME, "gaming", T0)
        assert model_paused() is True
        now[0] = T0 + SESSION
        assert model_paused() is False
        set_model_paused(lambda: 1 / 0)
        assert model_paused() is False                                              # a failing check never pauses the model
    finally:
        set_model_paused(lambda: False)


def test_no_request_reaches_ollama_while_paused(monkeypatch) -> None:
    import requests
    from conversation_engine.model_types import LLMGenerationError
    from conversation_engine.ollama_adapter import OllamaConversationModel
    called: list = []
    monkeypatch.setattr(requests, "post", lambda *a, **k: called.append(a))
    set_model_paused(lambda: True)
    try:
        model = OllamaConversationModel(host="http://127.0.0.1:1", model_name="m")
        with pytest.raises(LLMGenerationError):
            model.generate(request=type("R", (), {"messages": [], "max_output_characters": 10})())
        assert called == []
    finally:
        set_model_paused(lambda: False)
