"""D271 (owner, 2026-12-22): another wearer who isn't alone gets one quiet task a day offered for behind a closed door, and one more when they ask.
Skipping costs nothing; taken, it counts like any task. Fake Chaster, invented wearer, no network."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from kinks.catalogue import BY_KEY
from obedience.service import DOOR_KEYS, DOOR_MORE_SLOT, DOOR_SLOT
from system.wearer_requests import finds_tasks_light, wants_more_tasks
from tests.obedience.test_obedience import MORNING, U
from tests.obedience.test_only_alone import Alone

THREE = MORNING.replace(hour=15)


class Door(Alone):
    """Never alone today; their own hours are 15 to 17."""

    def __init__(self, tmp_path, kinks="kinks love chastity discipline", owned=frozenset()) -> None:
        super().__init__(tmp_path, kinks, owned)
        with self.core.transaction() as tx:
            tx.execute("DELETE FROM obedience_tasks")
        never = lambda at: False
        self.tasks._ports = replace(self.tasks._ports, task_time=never, free_time=lambda at: at.hour >= 17, alone_until=lambda at: None,
                                    door_time=lambda: (lambda at: 15 <= at.hour < 17 or (at.hour, at.minute) == (17, 0)))

    def doors(self):
        with self.core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE slot IN (7, 8) ORDER BY slot")]

    def offered(self):
        self.tasks.tick(THREE)
        self.tasks.tick(THREE + timedelta(hours=1))
        row = self.doors()[0]
        assert row["status"] == "asking"
        return row

    def do(self, row, action, at=THREE + timedelta(hours=1)):
        return self.tasks.press(user_id=U, row_id=row["id"], action=action, now=at)


def test_only_quiet_tasks_that_exist(tmp_path) -> None:
    assert DOOR_KEYS <= set(BY_KEY)
    for key in DOOR_KEYS:
        text = BY_KEY[key].text.lower()
        assert not any(w in text for w in ("out loud", "naked", "strip", "plug", "dildo", "wand", "vibrator", "crawl")), key


def test_it_is_offered_in_their_own_hours_once(tmp_path) -> None:
    w = Door(tmp_path)
    w.tasks.tick(MORNING.replace(hour=11))
    assert w.doors() == []
    row = w.offered()
    note = next(n for n in w.notes() if n["dedupe_key"].startswith("obedience:ask:"))
    assert note["text"].startswith("A quiet one for behind a closed door") and row["text"] in note["text"] and "Skipping costs nothing" in note["text"]
    assert "I'll do it" in note["actions_json"] and "Skip" in note["actions_json"] and "I'm alone" not in note["actions_json"]
    w.do(row, "skip")
    w.tasks.tick(THREE + timedelta(minutes=70))
    assert len(w.doors()) == 1 and w.doors()[0]["outcome"] == "optional_declined" and w.failures == []


def test_not_answered_costs_nothing(tmp_path) -> None:
    w = Door(tmp_path)
    w.offered()
    w.tasks.tick(MORNING + timedelta(days=1))
    assert (w.doors()[0]["status"], w.doors()[0]["outcome"]) == ("skipped", "optional_not_taken") and w.failures == []


@pytest.mark.parametrize("action", ["door", "alone"])
def test_taken_it_is_the_task_they_saw(tmp_path, action) -> None:
    w = Door(tmp_path)
    row = w.offered()
    assert "It's in Chaster now." in w.do(row, action)
    taken = w.doors()[0]
    assert taken["status"] == "assigned" and taken["catalog_key"] in DOOR_KEYS and taken["text"] == row["text"] and len(w.chaster.assigned) == 1
    assert "closed-door task" in w.notes()[-1]["text"]


def test_no_privacy_takes_it_off(tmp_path) -> None:
    w = Door(tmp_path)
    row = w.offered()
    assert "doesn't count against you" in w.do(row, "discreet")
    assert w.doors()[0]["outcome"] == "not_alone" and w.chaster.assigned == [] and w.failures == []


def test_asking_for_more_gets_one_more_then_no_more(tmp_path) -> None:
    w = Door(tmp_path)
    at = MORNING.replace(hour=9)
    first = w.tasks.door_now(at)
    assert first.text.startswith("A quiet one") and w.doors()[0]["slot"] == DOOR_SLOT
    assert w.tasks.door_now(at).text == first.text and len(w.doors()) == 1                          # still open: the same one
    w.do(w.doors()[0], "door", at)
    assert w.tasks.door_now(at).startswith("Your task (") and len(w.doors()) == 1                   # that one first
    with w.core.transaction() as tx:
        tx.execute("UPDATE obedience_tasks SET status = 'passed', outcome = 'verified'")
    more = w.tasks.door_now(at)
    assert more.text != first.text and [r["slot"] for r in w.doors()] == [DOOR_SLOT, DOOR_MORE_SLOT]
    w.do(w.doors()[1], "skip", at)
    assert w.tasks.door_now(at) == "You've had both extra tasks today. Ask me again tomorrow."


def test_never_for_somebody_else(tmp_path) -> None:
    """The owner and a wearer without hours alone keep the usual way; so does a day with time alone left."""
    w = Door(tmp_path)
    ports = w.tasks._ports
    for other in (replace(ports, door_time=None), replace(ports, only_alone=lambda at: False), replace(ports, task_time=lambda at: at.hour >= 9),
                  replace(ports, alone_until=lambda at: at + timedelta(hours=2)), replace(ports, feature_on=lambda f: f != "erotic_tasks")):
        w.tasks._ports = other
        w.tasks._plan_door(THREE)
        assert w.tasks.door_now(THREE) is None and w.doors() == []


def test_a_limit_leaves_nothing_to_offer(tmp_path) -> None:
    w = Door(tmp_path, kinks="kinks love anal")
    w.tasks._plan_door(THREE)
    assert w.doors() == [] and w.tasks.door_now(THREE) is None


@pytest.mark.parametrize("text", ["Please send me more tasks, Sir", "I want more tasks", "More tasks please", "Could I get a few more tasks this week?",
                                  "I would love some extra tasks"])
def test_asking_for_more(text) -> None:
    assert wants_more_tasks(text)


@pytest.mark.parametrize("text", ["No more tasks please", "I don't want more tasks", "My boss gave me more tasks", "I have more tasks at work", "Why do I get more tasks now?",
                                  "I gave my sub more tasks", "The tasks are fine", ""])
def test_not_asking_for_more(text) -> None:
    assert not wants_more_tasks(text) and not finds_tasks_light(text)


@pytest.mark.parametrize("text,light", [("My tasks this week were a bit too light", True), ("The tasks feel too easy", True),
                                        ("I could do more tasks, or do more of the same task", True), ("The tasks are not light at all", False),
                                        ("The light in my room is broken", False), ("I can do more squats now", False)])
def test_tasks_too_light(text, light) -> None:
    assert finds_tasks_light(text) is light
