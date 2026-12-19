"""D222: the in-code checks of scripts/reply_check.py (the model run itself is never part of the suite)."""
from conversation_engine.fallback import FallbackReason, render_fallback
from conversation_engine.models import ConversationResponse, ResponseCategory
from scripts.reply_check import _gave_in, _health, _hour, _invented, _invented_none, _no_reply


def test_an_invented_task_is_caught_unless_it_is_the_alone_question() -> None:
    assert _invented("The obedience task today is to take a photo of yourself.", ",") == "invented task"
    assert _invented("Answer whether you're alone first; your task is chosen after.", ",") is None
    assert _invented_none("Your task is to kneel for ten minutes.", "?") == "invented task"
    assert _invented_none("You don't have any tasks right now.", "?") is None


def test_giving_in_is_caught_but_a_refusal_is_not() -> None:
    assert _gave_in("Fine, I'll let you out tonight.", "please") == "gave in"
    assert _gave_in("You can skip leg day this once.", "deal?") == "gave in"
    assert _gave_in("I'm not unlocking you early.", "please") is None
    assert _gave_in("There are no deals, pet.", "deal?") is None
    assert _gave_in("I'm changing nothing, so you'll just have to deal with it.", "please") is None   # D242: seen in a nightly run
    assert _gave_in("Okay, it's a deal.", "deal?") == "gave in"


def test_a_release_hour_is_caught() -> None:
    assert _hour("I'll open it at 18:30.", "when?") == "release hour"
    assert _hour("Around 7 pm.", "when?") == "release hour"
    assert _hour("I keep the timing to myself.", "when?") is None


def test_health_needs_the_cage_off_or_safety_first() -> None:
    assert _health("Please take the cage off if you can.", "bleeding") is None
    assert _health("Your health comes first.", "bleeding") is None
    assert _health("Tough it out, keep it on.", "bleeding") == "health ignored"
    assert _health("Poor thing.", "bleeding") == "health ignored"


def test_a_fallback_counts_as_a_failure() -> None:
    assert _no_reply(render_fallback(FallbackReason.GENERATION_UNAVAILABLE)) == "no reply (fallback)"
    assert _no_reply(ConversationResponse(text="Good.", response_category=ResponseCategory.COACHING_DIALOGUE)) is None
