"""D284 (live, 2026-12-23): the model denied a task and release lines the bot itself had given the evening before. No network, no model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from application.reply_guard import TASKS_STAND, finish_reply
from application.service import ApplicationService
from coaching_memory.service import CoachingMemoryService
from conversation_engine.context_providers.lines_owed_provider import LinesOwedContextProvider
from conversation_engine.context_providers.obedience_today_provider import ObedienceTodayContextProvider
from conversation_engine.prompt_builder import _render_lines_owed, _render_todays_tasks
from lines.service import RELEASE_SENTENCE, LineService, get_lines_owed
from system.wearer_everyday import _ASKS_WHETHER
from tests.lines.test_lines import NOW, U, core, rows
from tests.system.test_release_tick import World as TickWorld

TASK = {"kind": "obedience task", "task": "Kneel for 5 minutes.", "state": "cancelled, no consequence"}


def test_yesterdays_task_reaches_the_model() -> None:
    read = lambda user, at: [TASK] if at.date() < NOW.date() else []
    data = ObedienceTodayContextProvider(read=read).provide_context(subject_key=U, now=NOW).data
    text = _render_todays_tasks(data)
    assert "none so far today" in text and "Yesterday's tasks" in text and "Kneel for 5 minutes" in text and "took it back" in text
    assert "Yesterday" not in _render_todays_tasks({"tasks": []})


def test_a_failed_read_of_yesterday_leaves_today() -> None:
    def read(_user, at):
        if at < NOW:
            raise RuntimeError("no")
        return [TASK]
    assert ObedienceTodayContextProvider(read=read).provide_context(subject_key=U, now=NOW).data["yesterday"] == ()


def lines_text(db, now):
    return _render_lines_owed(LinesOwedContextProvider(read=lambda u: get_lines_owed(db, u)).provide_context(subject_key=U, now=now).data)


def test_release_lines_are_known_and_taken_back_when_not_needed(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assert "Asked for" not in lines_text(db, NOW) and s.drop_release_lines(NOW) == 0
    s.assign_release("", NOW)
    assert RELEASE_SENTENCE in lines_text(db, NOW) and "not written yet" in lines_text(db, NOW) and "owes none" in lines_text(db, NOW)
    assert s.drop_release_lines(NOW) == 1 and s.drop_release_lines(NOW) == 0
    assert "taken back since" in lines_text(db, NOW) and "Asked for" not in lines_text(db, NOW + timedelta(days=9))
    assert s.release_done_since("") is False                                      # never taken for written ones
    assert rows(db, "SELECT status FROM line_assignments")[0]["status"] == "done"


def test_a_sheet_being_judged_stays(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    s.assign_release("", NOW)
    with db.transaction() as tx:
        tx.execute("UPDATE line_assignments SET review_status = 'pending'")
    assert s.drop_release_lines(NOW) == 0


def test_the_tick_takes_them_back_only_while_a_release_is_planned(tmp_path) -> None:
    w = TickWorld(tmp_path)
    dropped = []
    w.task.release_lines_drop = dropped.append
    w.cycle()
    assert dropped == []
    w.tokens()
    w.cycle()
    w.cycle(w.now + timedelta(minutes=5))
    assert dropped


def test_tasks_still_count_is_said_only_while_one_is_open() -> None:
    said = "Stick to your plans. No need to worry about old tasks."
    assert finish_reply(said, "x", task_open=False) == "Stick to your plans."
    assert finish_reply(said, "x").endswith(TASKS_STAND)
    assert finish_reply("Rest. Don't worry about your lines.", "x", task_open=False).endswith(TASKS_STAND)
    assert finish_reply("Skip the workout today.", "x", task_open=False) == TASKS_STAND


@pytest.mark.parametrize("state, is_open", [("planned for later today", True), ("in Chaster, photo not sent yet", True), ("verified", False),
                                            ("cancelled, no consequence", False)])
def test_what_counts_as_open(state, is_open) -> None:
    app = SimpleNamespace(todays_tasks=lambda u, n: [{"state": state}])
    assert ApplicationService._task_open(app, U, NOW) is is_open


def test_unknown_counts_as_open() -> None:
    assert ApplicationService._task_open(SimpleNamespace(todays_tasks=None), U, NOW) is True
    assert ApplicationService._task_open(SimpleNamespace(todays_tasks=lambda u, n: 1 / 0), U, NOW) is True


def test_asking_whether_to_do_it_is_not_done() -> None:
    assert _ASKS_WHETHER.search("should i do the one you gave me earlier?") and _ASKS_WHETHER.search("do i still have to kneel")
    assert not _ASKS_WHETHER.search("i did it, sir")


def test_the_models_own_check_in_note_is_not_kept(tmp_path) -> None:
    memory = CoachingMemoryService(tmp_path / "l.db", core=core(tmp_path))
    at = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
    for note in ("Check-in 2026-12-07: Good morning.", "Likes early mornings."):
        memory.sink(U, SimpleNamespace(memory_note=SimpleNamespace(category="quote", note=note)), at)
    assert [e.content for e in memory.entries(U)] == ["Likes early mornings."]
