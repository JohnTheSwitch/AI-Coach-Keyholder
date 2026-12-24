"""D293 (live, 2026-12-24): a question about today's check-ins is answered from the records, a waiting plug set starts by a message, and a slow model
never holds up a button."""

from __future__ import annotations

import asyncio
import time

import pytest

import notifications.dispatcher as dispatcher
from application.service import _CHECK_IN_ALONE, _CHECK_IN_ASK, _asked_plainly
from conversation_engine.guardrails import build_guardrails
from conversation_engine.prompt_builder import _render_check_ins
from conversation_engine.refusals import misses_the_point
from notifications.dispatcher import NotificationDispatcher
from tests.lines.test_lines import NOW, U, assign, core as lines_core
from tests.lines.test_plug_instead import FakeToy, only, plug, text
from tests.recovery_tasks.test_recovery_tasks import FakeChaster
from tests.supervision.test_checkins import MON, U as WEARER, Env, local


@pytest.mark.parametrize("said", ["Did you register a check-in today?", "did you get my check in", "Mistress, did I do the photo check in today or did I forget?",
                                  "Have I missed a check-in today?", "Was my check-in recorded?", "is there a check-in waiting for me?"])
def test_a_question_about_todays_check_ins(said) -> None:
    assert _CHECK_IN_ASK.fullmatch(_asked_plainly(said))


@pytest.mark.parametrize("said", ["Did I miss a check-in yesterday?", "Is there another check-in today?", "Is there a check-in later?", "Did you get my check-in on Monday?",
                                  "When is my check-in?", "Is the check-in tomorrow?", "I did my check-in", "Why did you give me a check-in?"])
def test_another_day_or_one_to_come_is_not(said) -> None:
    assert not _CHECK_IN_ASK.fullmatch(_asked_plainly(said))


def test_a_bare_check_in() -> None:
    assert _CHECK_IN_ALONE.fullmatch(_asked_plainly("Check in")) and _CHECK_IN_ALONE.fullmatch(_asked_plainly("My check-in, Mistress"))
    assert not _CHECK_IN_ALONE.fullmatch(_asked_plainly("Check in: I was at work all day"))


def test_today_from_the_records_never_the_next_one(tmp_path) -> None:
    env = Env(tmp_path, score=0.6)
    env.svc.tick(local(MON, 9))
    assert len(env.rows()) == 2 and env.svc.today_text(WEARER, local(MON, 9)) == "I haven't asked you for a check-in today."     # planned ones stay secret
    due = env.first_due()
    env.svc.tick(due)
    assert "Your check-in is still waiting for your answer, by " in env.svc.today_text(WEARER, due)
    env.svc.on_user_message(WEARER, "All good, I went for a run", due)
    said = env.svc.today_text(WEARER, due)
    assert said.startswith("Your check-in came in at ") and said.endswith("Nothing is waiting for an answer right now.")
    assert env.svc.today_text("somebody else", due) is None


def test_the_model_has_them_and_cannot_copy_the_lock_line() -> None:
    assert "Your check-in came in at 14:00." in _render_check_ins({"text": "Your check-in came in at 14:00."})
    assert "I don't know yet whether you're locked" not in build_guardrails()
    line = "I don’t know yet whether you're locked. But darling, I'm always here."
    assert misses_the_point(line, "Check in", ()) and not misses_the_point(line, "Am I locked?", ())


def test_start_brings_the_button_of_a_waiting_plug_set(tmp_path) -> None:
    db, chaster, toy = lines_core(tmp_path), FakeChaster(), FakeToy()
    s = plug(db, chaster, toy)
    assign(s, db, "penalty_warning.recorded")
    assert s.take(U, "I wanna start", NOW) is None                         # nothing waits: an ordinary message
    rid = only(db)["id"]
    s.press(user_id=U, row_id=rid, action="plug", now=NOW)
    s.paper_tick(NOW)
    for said in ("I wanna start", "It's in", "Can I start now?", "ok, let's start", "I'm ready"):
        reply = s.take(U, said, NOW)
        assert reply is not None and "40 minutes" in reply.text and reply.actions[0].action_id == f"lines:plugrun:{rid}", said
    assert s.take(U, "I wanna start running in spring", NOW) is None
    text(s.press(user_id=U, row_id=rid, action="plugrun", now=NOW))
    toy.finish(2400)
    assert s.take(U, "I wanna start", NOW) is None                         # it has run


def test_a_slow_model_never_holds_up_a_button(monkeypatch) -> None:
    from application.models import ActionSpec
    from notifications.queue import Notification
    monkeypatch.setattr(dispatcher, "VOICE_WITHIN_BUTTONS", 0.05)
    d = NotificationDispatcher(None, deliver=None)
    d.voice = lambda n: time.sleep(0.4) or "too late"
    button = Notification(id="1", user_id=U, kind="lines", text="Your plug set is in Chaster.", embed=None, actions=(ActionSpec(action_id="a:b:c", label="Go"),),
                          immediate=False, attempts=0)
    assert asyncio.run(d._in_her_words(button)).text == "Your plug set is in Chaster."
    from dataclasses import replace
    assert asyncio.run(d._in_her_words(replace(button, actions=()))).text == "too late"


def test_the_service_answers_without_the_model(tmp_path) -> None:
    from tests.application.test_chaster_llm_tool_integration import _apply_migrations, _incoming
    from tests.application.test_check_in_listener import build
    from infrastructure.database import Database
    db = Database(tmp_path / "test.db")
    _apply_migrations(db)
    heard = []
    service = build(db, tmp_path, lambda *a: heard.append(a) or False)
    service.check_ins_today = lambda user, now: "Your morning report came in at 11:23."
    assert service.handle_message(_incoming("Did you register a check-in today?", "m1")).text == "Your morning report came in at 11:23."
    assert heard == []                                                      # a question is no answer to a check-in
    assert service.handle_message(_incoming("Check in", "m2")).text == "Your morning report came in at 11:23." and len(heard) == 1
