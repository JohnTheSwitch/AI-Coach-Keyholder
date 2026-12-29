"""D190 (owner, 2026-12-12: automated messages "should have a touch from the bot"): her words are used only when they keep every fact. Invented texts."""

from __future__ import annotations

from conversation_engine.voice import keeps_the_facts, keeps_the_question, voiceable

NOTICE = "Your sheet of lines was verified. That's done."
WINDOW = "A Penalty Window has started because of a confirmed rule problem. Your tokens can't be redeemed until it ends."
MORNING = "Good morning. Your morning report: tell me your plan for today, in your own words. Any answer counts. Due by 12:00; none by then counts as a missed check-in."


def test_a_rewrite_keeps_times_numbers_and_every_not() -> None:
    assert keeps_the_facts(MORNING, "Good morning, pet. Your morning report: tell me your plan for today in your own words. Any answer counts. It's due by 12:00; none by then counts as a missed check-in.")
    task = ("Your task for today is ready. Are you alone right now? Alone gets the full version, not alone a discreet one; both are mandatory. Answer when you "
            "can, even in quiet hours; unanswered at midnight counts as a missed task.")
    assert not keeps_the_facts(task, "I've got your task for today. Are you alone right now? If you're alone, you get the full version instead of a discreet one, "
                                     "and you need to do both. Answer whenever you can, but if I don't hear from you by midnight, it counts as a missed task.")
    assert not keeps_the_facts(MORNING, "Morning. Tell me your plan for today by 13:00; no answer is a miss.")             # another time
    assert not keeps_the_facts(MORNING, "Morning. Tell me your plan for today. It counts as a missed check-in by 12:00.")   # a "none" dropped
    assert keeps_the_facts(WINDOW, "You broke a rule, and it's confirmed: a Penalty Window has started. Your tokens can't be redeemed until it ends.")
    assert not keeps_the_facts(WINDOW, "A Penalty Window has started. Your tokens can be redeemed in 2 days.")              # a number added, a "not" lost
    assert not keeps_the_facts(NOTICE, "Good.")                                                                              # too short to be the same
    assert not keeps_the_facts("Press **Explain** and tell me.", "Press Explain and tell me.")                              # a button name lost
    assert not keeps_the_facts(NOTICE, None) and not keeps_the_facts(NOTICE, "  ")


def test_a_question_stays_a_question_without_times() -> None:
    q = "Tell me about your day, and how being locked felt today."
    assert keeps_the_question(q, "How was the trip to the lake, and how did the cage feel through it?")
    assert not keeps_the_question(q, "Tell me about your day.")                                          # no question
    assert not keeps_the_question(q, "Answer by 21:00: how was your day?")                              # a deadline of its own
    assert not keeps_the_question(q, "How was your day? " * 40)


def test_only_routine_short_notices_are_voiced() -> None:
    assert voiceable("lines", NOTICE) and voiceable("penalty_window", WINDOW)
    assert not voiceable("settings", NOTICE) and not voiceable("keyholder_inbox", NOTICE)                 # set-up and the owner's admin
    assert not voiceable("obedience_task", "Today's training:\n- Goblet squat: 3 x 10")                   # a list goes as it is
    assert not voiceable("lines", "x" * 800)


def test_the_dispatcher_sends_her_words_for_routine_notices_only(tmp_path) -> None:
    import asyncio
    from datetime import datetime, timezone

    from notifications.dispatcher import NotificationDispatcher
    from notifications.queue import DeliveryResult, NotificationQueue
    from tests.lines.test_lines import core
    now = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    db = core(tmp_path)
    queue = NotificationQueue(db.db_path, core=db)
    queue.enqueue(user_id="u", kind="lines", dedupe_key="a", text=NOTICE, now=now, immediate=True)
    queue.enqueue(user_id="u", kind="settings", dedupe_key="b", text="Your time zone is saved.", now=now, immediate=True)
    sent = []

    async def deliver(n):
        sent.append((n.kind, n.text))
        return DeliveryResult.DELIVERED

    dispatcher = NotificationDispatcher(queue, deliver=deliver)
    dispatcher.voice = lambda n: "Good. " + n.text
    asyncio.run(dispatcher.run_once(now))
    assert sorted(sent) == [("lines", "Good. " + NOTICE), ("settings", "Your time zone is saved.")]
    dispatcher.voice = lambda n: (_ for _ in ()).throw(RuntimeError("model down"))
    queue.enqueue(user_id="u", kind="lines", dedupe_key="c", text=NOTICE, now=now, immediate=True)
    asyncio.run(dispatcher.run_once(now))
    assert sent[-1] == ("lines", NOTICE)                                             # a failure sends the original


def test_a_warning_gets_no_invented_remark() -> None:
    """Live, 2026-12-22: "I hope you're being careful with what you're asking for" was added to a Warning notice."""
    from conversation_engine.voice import adds_a_remark
    notice = "A confirmed rule problem was recorded as a Warning. No Penalty Window started and your lock is unchanged."
    assert adds_a_remark(notice, notice[:-1] + ", darling. Mm, I hope you're being careful with what you're asking for.")
    assert not adds_a_remark(notice, "A confirmed rule problem was recorded as a Warning, darling. No Penalty Window started and your lock is unchanged.")
    assert not adds_a_remark("Your task was verified. Good.", "Your task was verified. Such lovely obedience today.")


def test_a_part_of_a_token_never_becomes_a_whole_one() -> None:
    text = "Send me last night's score. A score of 70 or more adds to your next token at midnight, if the day stays clean."
    assert keeps_the_facts(text, "Send me last night's score, darling. A score of 70 or more adds to your next token at midnight, if the day stays clean.")
    assert not keeps_the_facts(text, "Send me last night's score, darling. A score of 70 or more earns you a token at midnight, if the day stays clean. More, adds.")


def test_what_the_toy_does_right_now_is_never_reworded() -> None:
    """D322 (live, 2026-12-29): "you should have felt a short buzz" waited for a slow model and came a minute after the buzz."""
    from conversation_engine.voice import voiceable
    from obedience.service import TOY_PROBLEM, TOY_STARTED
    assert not voiceable("lines", TOY_STARTED) and not voiceable("obedience_task", TOY_PROBLEM)
    assert voiceable("lines", "Plug set verified: 45 lines paid. Both sets are done.")
