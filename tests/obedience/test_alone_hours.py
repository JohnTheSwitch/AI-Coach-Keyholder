"""D161: on a day a wearer says when they are alone, the daily task comes only then, also during the work day; a planned one moves there; a safeword
ends what is open with no consequence. Fake Chaster, no network."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from obedience.service import PHOTO_DEADLINE
from tests.obedience.test_obedience import MORNING, U, World


def alone(w: World, start: int, end: int) -> None:
    inside = lambda at: start <= at.hour < end
    evening = lambda at: 17 <= at.hour < 22
    w.tasks._ports = replace(w.tasks._ports, task_time=inside, free_time=lambda at: evening(at) or inside(at))


def evening_only(w: World) -> None:
    evening = lambda at: 17 <= at.hour < 22
    w.tasks._ports = replace(w.tasks._ports, task_time=evening, free_time=evening)


def test_the_task_comes_while_they_are_alone(tmp_path) -> None:
    w = World(tmp_path)
    alone(w, 9, 15)
    w.tasks.tick(MORNING)
    assert MORNING < w.due() and w.due() + PHOTO_DEADLINE <= MORNING.replace(hour=15)
    w.start()
    assert w.row()["status"] == "assigned" and len(w.chaster.assigned) == 1


def test_no_time_alone_left_means_no_task_that_evening(tmp_path) -> None:
    w = World(tmp_path)
    alone(w, 9, 15)
    for hour in (15, 17, 20):
        w.tasks.tick(MORNING.replace(hour=hour))
    with w.core.transaction() as tx:
        assert tx.fetch_one("SELECT 1 FROM obedience_tasks") is None


def test_a_planned_task_moves_into_the_hours(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks._ports = replace(w.tasks._ports, task_time=lambda at: 17 <= at.hour < 22)
    w.tasks.tick(MORNING)
    assert w.due().hour >= 17
    alone(w, 9, 15)
    assert w.tasks.replan_today(MORNING) and w.due().hour < 15
    assert not w.tasks.replan_today(MORNING)                               # already inside: it stays
    alone(w, 8, 9)
    assert not w.tasks.replan_today(MORNING + timedelta(hours=1)) and w.row()["status"] == "skipped" and w.failures == []


def test_without_the_hours_nothing_changes(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    due = w.due()
    assert not w.tasks.replan_today(MORNING) and w.due() == due


def test_a_safeword_ends_the_open_task_with_no_consequence(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    assert w.tasks.stop_today(w.due()) and (w.row()["status"], w.row()["outcome"]) == ("cancelled", "health_or_safety")
    assert w.failures == [] and not w.tasks.stop_today(w.due()) and w.tasks.user_id == U
