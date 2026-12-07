"""Live, 2026-12-07: a wardrobe board task came as "Your task for today" with "door closed ... Never numbing lube, never overnight", and the
leg day ended with the lube line too. The erotic reminders go on erotic tasks only, and a board task is called one."""

from __future__ import annotations

from obedience.service import DISCRETION, SAFETY, STOP_LINE, Task, plan_board_task
from tests.obedience.test_obedience import MORNING, U, World


def card(w):
    row_id = w.row()["id"]
    with w.core.transaction() as tx:
        return tx.fetch_one("SELECT text FROM notifications WHERE dedupe_key = ?", (f"obedience:task:{row_id}",))["text"]


def test_a_chore_on_the_board_gets_no_erotic_reminder_and_keeps_it_for_later(tmp_path) -> None:
    w = World(tmp_path)
    plan_board_task(w.core, U, MORNING.date(), "wardrobe", "Wardrobe sorted. Photo of the open wardrobe only.", MORNING)
    w.tasks.tick(MORNING)
    text = card(w)
    assert text.startswith("Your board task is in Chaster now") and DISCRETION not in text and "numbing" not in text
    assert w.tasks._reminder_due(MORNING)                                  # the weekly reminder was not used up


def test_an_erotic_board_task_still_gets_it(tmp_path) -> None:
    w = World(tmp_path)
    plan_board_task(w.core, U, MORNING.date(), "e:pose:kneel", "Kneel 10 minutes, hands behind the head. Photo from behind, waist down only.",
                    MORNING)
    w.tasks.tick(MORNING)
    assert DISCRETION in card(w) and SAFETY in card(w)


def test_a_workout_keeps_only_the_stop_line(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks._pick = lambda day, mode="alone", owned=None, **kw: Task("workout_pushups", "50 push-ups. Photo of the floor only.", "workout")
    w.tasks.tick(MORNING)
    w.start(w.due())
    text = card(w)
    assert STOP_LINE in text and "numbing" not in text and DISCRETION not in text


def test_a_verified_board_task_is_announced_once_by_the_board(tmp_path) -> None:
    from datetime import timedelta
    w = World(tmp_path)
    plan_board_task(w.core, U, MORNING.date(), "wardrobe", "Wardrobe sorted. Photo of the open wardrobe only.", MORNING)
    w.tasks.tick(MORNING)
    row = w.row()
    w.chaster.entries[row["task_id"]] = {"createdAt": (MORNING + timedelta(minutes=20)).isoformat(), "peerVerification": {"status": "verified"}}
    w.tasks.tick(MORNING + timedelta(minutes=25))
    assert w.row()["status"] == "passed"
    with w.core.transaction() as tx:
        assert tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (f"obedience:decided:{row['id']}",)) is None
