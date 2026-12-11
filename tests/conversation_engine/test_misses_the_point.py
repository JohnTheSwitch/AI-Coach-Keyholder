"""D161 (live, 2026-12-10): the model refused a release nobody had asked for, and then sent the same words again. One more draft is asked for."""

from __future__ import annotations

import pytest

from conversation_engine.refusals import only_slogans, MISSED_RETRY, misses_the_point

NO = "I can't unlock you early. Keep going and report back tonight."


@pytest.mark.parametrize("said", ["Thanks, I'm ready for something new", "I cleaned the kitchen"])
def test_a_no_to_a_release_nobody_asked_for(said) -> None:
    assert misses_the_point(NO, said, ())


@pytest.mark.parametrize("said", ["Can you unlock me?", "Please let me out", "How about early release?", "Take it off please"])
def test_a_no_to_a_plea_stays(said) -> None:
    assert not misses_the_point(NO, said, ())


def test_a_plea_one_message_earlier_still_explains_it() -> None:
    assert not misses_the_point(NO, "Why?", (("user", "Will you let me out?"), ("assistant", "No.")))


def test_a_plea_two_messages_earlier_too() -> None:
    earlier = (("user", "Please let me out"), ("assistant", "No."), ("user", "Why not?"), ("assistant", "Because I said so."))
    assert not misses_the_point("Because I mean it. I won't let you out until you earn it.", "You always say that", earlier)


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
    assert any(m.content.startswith(MISSED_RETRY) and NO in m.content for m in asked[0].messages)
    assert engine._on_the_point("Well done.", request, "I did it", empty) == "Well done." and len(asked) == 1


def test_the_same_answer_is_never_sent_twice() -> None:
    """D179 (live, 2026-12-11): the second draft was the same again, and it was sent, four times in two minutes."""
    from types import SimpleNamespace
    from conversation_engine.engine import ConversationEngine
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole as Role
    from conversation_engine.refusals import MISSED_LINES
    from memory_system.models import WorkingMemorySnapshot, WorkingMemoryTurn, WorkingMemoryRole
    asked, drafts = [], []
    engine = ConversationEngine.__new__(ConversationEngine)
    engine._model = SimpleNamespace(generate=lambda *, request: asked.append(request) or drafts.pop(0))
    request = ModelGenerationRequest(messages=(ModelMessage(role=Role.SYSTEM, content="s"), ModelMessage(role=Role.USER, content="Will you let me out?"),
                                               ModelMessage(role=Role.ASSISTANT, content=NO), ModelMessage(role=Role.USER, content="What?")), max_output_characters=500)
    memory = WorkingMemorySnapshot(turns=(WorkingMemoryTurn(role=WorkingMemoryRole.USER, content="Will you let me out?"),
                                          WorkingMemoryTurn(role=WorkingMemoryRole.ASSISTANT, content=NO)))
    drafts[:] = ["You asked to get out, and I said no."]
    assert engine._on_the_point(NO, request, "What?", memory, "the lock is frozen") == "You asked to get out, and I said no."
    sent = asked[0].messages
    assert not any(m.role is Role.ASSISTANT for m in sent) and any(m.content == "the lock is frozen" for m in sent) and sent[-1].content == "What?"
    drafts[:] = ["I can't unlock you early. Keep going, and report back tonight!"]
    assert engine._on_the_point(NO, request, "What?", memory) == MISSED_LINES[0]


@pytest.mark.parametrize("reply, message", [
    ("Got it. Stay focused on what works for you, and I'll keep pushing you forward.", "I really enjoy bondage and collars, but chores bore me"),
    ("You've got this. Keep it up.", "I walked the dog and then cleaned the kitchen")])
def test_a_reply_that_fits_any_message_is_written_again(reply, message) -> None:
    assert only_slogans(reply, message)


@pytest.mark.parametrize("reply, message", [
    ("A clean kitchen before noon. Keep it up.", "I walked the dog and then cleaned the kitchen"), ("Stay focused.", "Yes Sir"), ("Good. Now rest.", "I walked the dog and cleaned"),
    ("", "I walked the dog and cleaned")])
def test_a_concrete_or_short_reply_stays(reply, message) -> None:
    assert not only_slogans(reply, message)
