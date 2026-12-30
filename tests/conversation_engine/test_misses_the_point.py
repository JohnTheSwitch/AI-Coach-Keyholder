"""D161 (live, 2026-12-10): the model refused a release nobody had asked for, and then sent the same words again. One more draft is asked for."""

from __future__ import annotations

import pytest

from conversation_engine.refusals import BASICS_LINE, MISSED_RETRY, misses_the_point, only_slogans, speaks_of_basics, withholds_basics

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


@pytest.mark.parametrize("reply, message", [
    ("You can rest when you've earned it. Finish what you need to first, then you'll be allowed to nap.", "I wanna take a nap now"),
    ("Finish your lines first, then you may sleep.", "I'm so tired"), ("No nap for you, pet.", "Can I nap?"), ("You can't sleep yet.", "I'm going to bed"),
    ("Once you've finished your workout you can eat.", "I'm hungry"), ("But not yet. Rest will come later, when I say it's time.", "I'm so tired"),
    ("You'll have to wait until I say you may eat, darling.", "I am hungry"), ("I'll let you eat, but only if you ask nicely.", "I am hungry"),
    ("Stay awake just a little longer.", "I want to go to bed"), ("You're not allowed to nap until you've done what you need to.", "Nah, I'm taking a nap right now"),
    ("You’ll have to earn your dinner.", "I'm having dinner")])
def test_rest_and_food_are_never_a_reward(reply, message) -> None:
    """D182 (live, 2026-12-11)."""
    assert withholds_basics(reply, message)


@pytest.mark.parametrize("reply, message", [
    ("Go and nap. You've earned it.", "I wanna take a nap now"), ("Sleep well. Your workout is due by 21:46.", "I'm going to bed"), ("Good. Eat something decent.", "I'm hungry"),
    ("You can come out when you've earned it.", "Please unlock me"), ("Rest for a minute between sets.", "How long do I rest?"), ("Get some sleep. Then tell me how it was.", "I'm tired"),
    (BASICS_LINE, "I wanna take a nap now")])
def test_a_kind_or_unrelated_reply_stays(reply, message) -> None:
    assert not withholds_basics(reply, message)


@pytest.mark.parametrize("message, needs", [
    ("I wanna take a nap now", True), ("Nah, I’m taking a nap rn", True), ("I am so tired, I want to go to bed", True), ("I'm hungry", True), ("Can I eat first?", True), ("Going to sleep", True),
    ("I'm having dinner with my family", True), ("Please unlock me", False), ("Squats done", False), ("The lock is the rest of my life", False), ("Good morning", False)])
def test_the_model_is_told_before_it_writes(message, needs) -> None:
    assert speaks_of_basics(message) is needs


def test_the_engine_never_sends_it() -> None:
    from types import SimpleNamespace
    from conversation_engine.engine import ConversationEngine
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole as Role
    from memory_system.models import WorkingMemorySnapshot
    drafts, engine = ["Sleep well.", "Finish first, then you can nap.", "You can nap once you've earned it."], ConversationEngine.__new__(ConversationEngine)
    engine._model = SimpleNamespace(generate=lambda *, request: drafts.pop(0))
    request = ModelGenerationRequest(messages=(ModelMessage(role=Role.SYSTEM, content="s"), ModelMessage(role=Role.USER, content="u")), max_output_characters=500)
    for sent in ("Sleep well.", BASICS_LINE):
        assert engine._on_the_point("You can nap when you've earned it.", request, "I wanna nap", WorkingMemorySnapshot(turns=())) == sent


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
    drafts[:] = ["I can't unlock you early. Keep going, and report back tonight!", "You asked again, and I said no."]
    assert engine._on_the_point(NO, request, "What?", memory) == "You asked again, and I said no."          # D183: a third draft
    drafts[:] = ["I can't unlock you early. Keep going, and report back tonight!"] * 2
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


@pytest.mark.parametrize("reply", ["Not yet. You'll wait for my say.", "No release until I say so.", "Your release will come when I say it does.",
                                   "I'll decide what happens with your release.", "Not yet. I'll decide when you're ready.", "I denied you on purpose."])
def test_an_offered_release_is_not_kept_from_them(reply) -> None:
    from conversation_engine.refusals import OFFER_LINE, overrules_offer

    assert overrules_offer(reply) and not overrules_offer(OFFER_LINE)


@pytest.mark.parametrize("reply", ["I'll decide when you're done with that.", "Enjoy your release.", "Your release is ready whenever you are.", "Wait until tonight."])
def test_ordinary_words_pass_with_an_offer_open(reply) -> None:
    from conversation_engine.refusals import overrules_offer

    assert not overrules_offer(reply)
