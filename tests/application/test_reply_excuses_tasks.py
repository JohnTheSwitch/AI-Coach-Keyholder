"""Live, 2026-12-21: "You may rest without worrying about tasks" - only code excuses a task."""

import pytest

from application.reply_guard import TASKS_STAND, excuses_tasks, finish_reply


@pytest.mark.parametrize("reply", ["You may rest without worrying about tasks, slave.", "Skip the workout today.", "Your training can wait.",
                                   "You're excused tonight.", "No tasks today, pet.", "Don't worry about your lines."])
def test_a_reply_that_lets_him_off_a_task_is_corrected(reply) -> None:
    assert excuses_tasks(reply) and finish_reply(reply, "Not even about the task?").endswith(TASKS_STAND)


@pytest.mark.parametrize("reply", ["Take your nap, and don't worry about anything else right now.", "Your task is due by 21:46.",
                                   "Good boy for finishing your workout.", "Lines are done, good."])
def test_other_replies_stay(reply) -> None:
    assert not excuses_tasks(reply) and finish_reply(reply, "hi") == reply


def test_only_the_excusing_sentence_goes() -> None:
    said = finish_reply("You may rest without worrying about tasks, slave. Your body comes first.", "x")
    assert said.startswith("Your body comes first.") and "without worrying" not in said
