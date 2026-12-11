"""D175 (live, 2026-12-11): a notice spoke of a confirmed incident, "What incident?" went to the model, and the whole answer was "Let me check."."""

from __future__ import annotations

from datetime import timedelta

import pytest

from application.natural_queries import asks_which_incident, read_only_command
from conversation_engine.refusals import misses_the_point
from infractions.signals import INCIDENTS_BACK, MAX_REASON, SignalKind, _whole_sentences
from system.release_token_forecast import moved_notice
from tests.infractions.test_detectors import DOMAIN, NOW, USER, World, verdict


@pytest.mark.parametrize("text", ["What incident?", "which incident", "What was the incident?", "What's the confirmed incident?", "Sorry Sir, what incident was that?", "What counted against me?",
                                  "What did I do wrong yesterday?", "What incident did I have on Thursday?", "Why did yesterday earn nothing?", "my incidents"])
def test_the_question(text) -> None:
    assert asks_which_incident(text)


@pytest.mark.parametrize("text", ["There was an incident at work", "What?", "I did something wrong", "What incident happened at your place on the way home", "What did I report?", ""])
def test_not_the_question(text) -> None:
    assert not asks_which_incident(text)
    assert read_only_command("What incident?") is None


def test_the_answer_comes_from_the_record(tmp_path) -> None:
    w = World(tmp_path)
    assert w.signals.recent_incidents(USER, NOW).text == "None. Nothing counted against you in the last 7 days."
    w.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s1", trust_domain=DOMAIN, now=NOW, detail="Today's workout failed.", wearer_text="What happened?",
                           window=(NOW - timedelta(hours=1), NOW))
    assert w.signals.recent_incidents(USER, NOW).text.startswith("None.")                   # only what counted, never an open question
    sid = w.q("SELECT id FROM infraction_signals")[0]["id"]
    w.model.replies.append(verdict("not_explained", "You had the whole afternoon."))
    w.signals.press(user_id=USER, signal_id=sid, action="explain", now=NOW)
    w.signals.capture(USER, "I was too lazy for it", NOW)
    w.advance(NOW + timedelta(minutes=5))
    w.advance(NOW + timedelta(hours=3)), w.advance(NOW + timedelta(hours=6))
    w.signals.local = lambda at: at + timedelta(hours=12)                                    # past midnight in their zone
    assert w.status() == [("obedience_missed", "confirmed")]
    said = w.signals.recent_incidents(USER, NOW + timedelta(hours=7)).text
    assert said.startswith("This one counted in the last 7 days.") and "Thursday 5 Nov: Today's workout failed." in said and "Why it counted: You had the whole afternoon." in said
    assert w.signals.recent_incidents("nobody", NOW).text.startswith("None.") and w.signals.recent_incidents(USER, NOW + INCIDENTS_BACK + timedelta(days=1)).text.startswith("None.")


def test_a_reason_is_never_cut_inside_a_sentence() -> None:
    long = "You opened it yourself. " * 60
    assert _whole_sentences("Short. ") == "Short." and _whole_sentences(None) == ""
    assert len(_whole_sentences(long)) <= MAX_REASON and _whole_sentences(long).endswith("yourself.") and _whole_sentences("word " * 400).endswith("word...")


def test_the_notice_says_how_to_ask() -> None:
    from datetime import date
    days = (date(2026, 12, 18), date(2026, 12, 19))
    assert '"what incident?"' in moved_notice(date(2026, 12, 10), "a confirmed incident: the day earned nothing", *days)
    assert "Ask me" not in moved_notice(date(2026, 12, 10), "a missed check-in", *days)


@pytest.mark.parametrize("reply, missed", [
    ("I don't know yet whether you're locked. Let me check.", True), ("One moment, I'll look into that!", True), ("I’ll check it for you.", True),
    ("Let me check your lockbox photo tomorrow evening.", False), ("I check your photos, so be honest.", False), ("Good. Now rest.", False)])
def test_a_promise_to_check_is_no_answer(reply, missed) -> None:
    assert misses_the_point(reply, "What was that about?", ()) is missed
