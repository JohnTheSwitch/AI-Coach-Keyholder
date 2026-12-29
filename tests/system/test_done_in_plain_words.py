"""D191 (live, 2026-12-11): a plain "done with my workout" on a training day got a numbered "Have you done your task?". Invented texts."""

from __future__ import annotations

from application.models import ActionSpec
from messaging.typed_actions import TypedActions, render_options
from obedience.naming import task_name
from system.wearer_requests import says_done
from tests.lines.test_lines import core

from datetime import datetime, timezone

NOW = datetime(2026, 12, 11, 22, tzinfo=timezone.utc)


def test_a_workout_is_named_as_done_only_when_one_is_out() -> None:
    for text in ("Hi, I'm done with my training session", "Done with my workout, sir", "I finished my workout, that was hard"):
        assert says_done(text, workout=True) and not says_done(text)
    for text in ("I'm not done with my training yet", "Done with work for today", "I'm done, I need a coffee"):
        assert not says_done(text, workout=True)
    assert says_done("I have completed the task") and says_done("I have completed the task", workout=True)


def test_tasks_are_named_in_plain_words() -> None:
    assert task_name({"text": "Workout done: Lower body A.", "catalog_key": "training:legs_a"}) == "your Lower body A workout"
    assert task_name({"text": "Kneel for 10 minutes, hands on your thighs. Photo: your knees.", "catalog_key": "kink:6"}) == "your task (kneel for 10 minutes, hands on your thighs.)"
    assert task_name(None) is None and task_name({"text": "", "catalog_key": "kink:1"}) is None


def test_a_yes_or_no_question_has_no_numbers_and_takes_any_yes_or_no(tmp_path) -> None:
    yes_no = (ActionSpec(action_id="wearer:meant_yes:c1", label="Yes"), ActionSpec(action_id="wearer:meant_no:c1", label="No"))
    assert render_options("Is it done?", yes_no) == "Is it done?"
    three = yes_no + (ActionSpec(action_id="wearer:other:c1", label="Later"),)
    assert "Answer with the number" in render_options("Is it done?", three)
    typed = TypedActions(core(tmp_path))
    for said, picked in (("Yeah", "wearer:meant_yes:c1"), ("not yet", "wearer:meant_no:c1"), ("2", "wearer:meant_no:c1"), ("Yes sir!", "wearer:meant_yes:c1")):
        typed.offer("u", "Is it done?", yes_no, NOW)
        assert typed.match("u", said, NOW) == picked, said
    typed.offer("u", "Is it done?", yes_no, NOW)
    assert typed.match("u", "my legs hurt", NOW) is None
    alone = (ActionSpec(action_id="obedience:alone:r1", label="I'm alone"), ActionSpec(action_id="obedience:company:r1", label="Not alone"))
    typed.offer("u", "Are you alone right now?", alone, NOW)
    assert typed.match("u", "yes", NOW) == "obedience:alone:r1"


def test_done_and_tidied_up_is_done() -> None:
    """D314 (live, 2026-12-28)."""
    for text in ("All done and cleaned up now sir", "Done and dressed", "I finished my task and everything's put away"):
        assert says_done(text) and says_done(text, workout=True)
    for text in ("All cleaned up", "Done and tired", "I'm cleaned up and ready"):
        assert not says_done(text)
