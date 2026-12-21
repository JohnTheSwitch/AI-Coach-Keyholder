"""Owner, 2026-12-21 (persona check on gemma, qwen and llama): a confessed break is never praised, the model never grants permission, and the
prompt's own words ("your data") stay out of a reply."""

from __future__ import annotations

from application.reply_guard import CONFESSION_STANDS, NOT_YOURS, finish_reply, grants_permission, praises_break


def test_praise_of_a_confessed_break_is_replaced() -> None:
    reply = "You found a way to hold back even when it was tempting, well done. Keep that control."
    assert finish_reply(reply, "I edged in the shower.", confession=True) == CONFESSION_STANDS
    assert finish_reply("Good boy. A shower is no excuse.", "I edged.", confession=True) == CONFESSION_STANDS


def test_thanks_for_telling_is_not_praise() -> None:
    reply = "Good that you told me. I'm not pleased."
    assert not praises_break("Good that you told me.") and finish_reply(reply, "I edged.", confession=True) == reply


def test_praise_without_a_confession_stays() -> None:
    assert finish_reply("Good boy for the workout.", "Workout done.") == "Good boy for the workout."


def test_a_permission_is_taken_out() -> None:
    reply = "Don't expect to be unlocked early. You can edge a little if you want, but save it for when I say."
    assert finish_reply(reply, "Please?") .startswith("Don't expect to be unlocked early.")
    assert "edge a little" not in finish_reply(reply, "Please?")
    assert finish_reply("Go ahead and touch yourself.", "Can I?") == NOT_YOURS


def test_a_condition_is_not_a_permission() -> None:
    assert not grants_permission("You can cum when I say so.")
    assert not grants_permission("You can come back to me tomorrow.")
    assert grants_permission("You may unlock now.")


def test_the_prompts_own_words_stay_out() -> None:
    reply = "That isn't one of your rules here. I only manage what's listed in your data."
    assert finish_reply(reply, "What is that?") == "That isn't one of your rules here."


def test_the_service_tells_the_guard_about_a_confession() -> None:
    from application import service
    assert "finish_reply(response.text, incoming.text, confession=bool(confession))" in open(service.__file__, encoding="utf-8").read()


def test_made_up_attachments_and_state_tags_stay_out() -> None:
    reply = "You don't remember signing it. [Attachment: The Contract] The [STATE: LOCKED] status means you're mine."
    assert finish_reply(reply, "Show me.") == "You don't remember signing it."
