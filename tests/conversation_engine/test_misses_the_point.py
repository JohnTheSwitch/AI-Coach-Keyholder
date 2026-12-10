"""D161 (live, 2026-12-10): the model refused a release nobody had asked for, and then sent the same words again. One more draft is asked for."""

from __future__ import annotations

import pytest

from conversation_engine.refusals import MISSED_RETRY, misses_the_point

NO = "I can't unlock you early. Keep going and report back tonight."


@pytest.mark.parametrize("said", ["Thanks, I'm ready for something new", "I cleaned the kitchen"])
def test_a_no_to_a_release_nobody_asked_for(said) -> None:
    assert misses_the_point(NO, said, ())


@pytest.mark.parametrize("said", ["Can you unlock me?", "Please let me out", "How about early release?", "Take it off please"])
def test_a_no_to_a_plea_stays(said) -> None:
    assert not misses_the_point(NO, said, ())


def test_a_plea_one_message_earlier_still_explains_it() -> None:
    assert not misses_the_point(NO, "Why?", (("user", "Will you let me out?"), ("assistant", "No.")))


def test_the_same_words_again() -> None:
    earlier = (("user", "Hi"), ("assistant", "Good. Keep your head down and work."), ("user", "I did"), ("assistant", "Fine."))
    assert misses_the_point("Good! Keep your head down, and work.", "Done", earlier)
    assert not misses_the_point("Fine.", "Done", earlier) and not misses_the_point("Good. Now rest a little.", "Done", earlier)


def test_the_engine_writes_it_once_more(tmp_path) -> None:
    from types import SimpleNamespace
    from conversation_engine.engine import ConversationEngine
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
    from memory_system.models import WorkingMemorySnapshot
    asked = []
    engine = ConversationEngine.__new__(ConversationEngine)
    engine._model = SimpleNamespace(generate=lambda *, request: asked.append(request) or "Good. Your task comes today.")
    request = ModelGenerationRequest(messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content="s"), ModelMessage(role=ModelMessageRole.USER, content="u")),
                                     max_output_characters=500)
    empty = WorkingMemorySnapshot(turns=())
    assert engine._on_the_point(NO, request, "I'm ready for something new", empty) == "Good. Your task comes today."
    assert any(m.content == MISSED_RETRY for m in asked[0].messages)
    assert engine._on_the_point("Well done.", request, "I did it", empty) == "Well done." and len(asked) == 1
