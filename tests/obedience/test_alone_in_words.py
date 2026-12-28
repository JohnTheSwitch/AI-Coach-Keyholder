"""D216 (live, 2026-12-16): a wearer typed that he was alone instead of pressing "I'm alone"; the chat model answered, the task never went
out and failed at midnight. While the alone question is open, plain words answer it like the buttons. Made-up words; no network."""

from __future__ import annotations

from datetime import timedelta

import pytest

from obedience.service import alone_in_words
from tests.obedience.test_obedience import MORNING, U, World


@pytest.mark.parametrize("text", ["I am alone now Sir", "I'm alone", "im home alone", "Alone now.", "I'm by myself now", "Nobody's home",
                                  "Jsem sám", "jsem teď sama", "Alone", "Yes, alone Sir."])
def test_alone(text) -> None:
    assert alone_in_words(text) == "alone"


@pytest.mark.parametrize("text", ["I'm not alone", "Not alone right now, sorry", "I am not home alone", "Someone's home", "Nejsem sám"])
def test_not_alone(text) -> None:
    assert alone_in_words(text) == "discreet"


@pytest.mark.parametrize("text", ["Thank you Sir", "I live alone with my dog", "Leave me alone", "Yes", "Alone?", "Not a fan of being alone"])
def test_neither(text) -> None:
    assert alone_in_words(text) is None


def test_it_answers_only_an_open_alone_question(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    assert w.tasks.alone_answer(U, "I am alone now Sir", MORNING) is None          # planned, not asked yet
    due = w.due()
    w.tasks.tick(due)
    assert w.row()["status"] == "asking"
    assert w.tasks.alone_answer(U, "Thank you Sir", due) is None
    assert w.tasks.alone_answer("someone-else", "I'm alone", due) is None
    assert w.tasks.alone_answer(U, "I am alone now Sir", due + timedelta(minutes=2)) == "Alone: the full version. It's in Chaster now."
    assert w.row()["status"] == "assigned" and w.chaster.assigned
    assert w.tasks.alone_answer(U, "I'm alone", due + timedelta(minutes=3)) is None   # answered already: the chat goes on


def test_the_message_service_is_wired_to_it() -> None:
    from types import SimpleNamespace
    from system.plans_wiring import wire_plans
    obedience = SimpleNamespace(user_id=U, alone_answer=lambda user_id, text, now: f"answered: {text}")
    service = SimpleNamespace()
    wire_plans(obedience, None, service, None)
    assert service.alone_answer(U, "I'm alone", MORNING) == "answered: I'm alone"


def test_asking_about_the_task_shows_the_open_question_again(tmp_path) -> None:
    """Live, 2026-12-21: "You said the task is ready" was answered by the model with "I didn't say that"."""
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    assert w.tasks.alone_answer(U, "Where is my task?", MORNING) is None            # not asked yet
    due = w.due()
    w.tasks.tick(due)
    card = w.tasks.alone_answer(U, "You said that the task is ready now", due)
    assert card.text.startswith("Yes, your task for today is ready. Are you alone right now?")
    assert "I'm alone" in [a.label for a in card.actions] and w.row()["status"] == "asking"


@pytest.mark.parametrize("text", ["I'm sick, what about the task?", "I can't do the task, I said so", "It hurts, when is the task over?", "I am done with the task",
                                  "Can I skip the task when I'm tired?", "What a day"])
def test_health_refusals_and_finished_tasks_are_left_alone(text) -> None:
    from obedience.service import asks_about_task
    assert not asks_about_task(text)


@pytest.mark.parametrize("text, meant", [("I’m alone and ready", "alone"), ("I´m home alone", "alone"), ("I’m not alone", "discreet")])
def test_a_phones_apostrophe(text, meant) -> None:
    """D288 (live, 2026-12-23)."""
    assert alone_in_words(text) == meant


@pytest.mark.parametrize("text", ["Yes miss, I’m ready now", "Ready", "ok I am ready Sir."])
def test_ready_shows_the_open_question_again(tmp_path, text) -> None:
    """Live, 2026-12-28: the chat model answered it with nonsense."""
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    assert w.tasks.alone_answer(U, text, MORNING) is None                            # not asked yet
    due = w.due()
    w.tasks.tick(due)
    card = w.tasks.alone_answer(U, text, due)
    assert card.text.startswith("Yes, your task for today is ready. Are you alone right now?")
    assert w.row()["status"] == "asking"


@pytest.mark.parametrize("text", ["I'm not ready", "Ready for bed", "Dinner is ready", "Yes"])
def test_other_words_are_not_ready(text) -> None:
    from obedience.service import says_ready
    assert not says_ready(text)


def _said(w, at, text) -> None:
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO conversation_messages (created_at, role, content) VALUES (?, 'user', ?)", (at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), text))


def test_a_lost_answer_is_taken_by_itself(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    due = w.due()
    _said(w, due - timedelta(minutes=5), "I'm alone")                               # before the question: no answer to it
    w.tasks.tick(due)
    w.tasks.tick(due + timedelta(minutes=10))
    assert w.row()["status"] == "asking"
    _said(w, due + timedelta(minutes=11), "I’m alone and ready")
    _said(w, due + timedelta(minutes=12), "Walking the dog first")
    w.tasks.tick(due + timedelta(minutes=13))                                       # may still be on its way through the chat
    assert w.row()["status"] == "asking"
    w.tasks.tick(due + timedelta(minutes=15))
    assert w.row()["status"] == "assigned" and w.row()["mode"] == "alone" and w.chaster.assigned


def test_only_the_apostrophe_changes() -> None:
    from infrastructure.text import typed
    assert typed("I’m Á `log squat 105`") == "I'm Á `log squat 105`" and typed(None) == ""
