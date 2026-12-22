"""D211 (owner, 2026-12-15): a wearer's evening message, caught up only when the bot came back in their night, was answered at 23:30 their time.
A late reply in their quiet hours waits in the notification queue for their morning. Invented texts."""

from __future__ import annotations

from datetime import timedelta

from tests.application.test_answer_later import _service
from tests.application.test_check_in_listener import core  # noqa: F401
from tests.application.test_chaster_llm_tool_integration import NOW, _incoming


def _rows(core):  # noqa: F811
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT kind, text, dedupe_key FROM notifications WHERE dedupe_key LIKE 'conversation:morning:%'")]


def test_a_late_reply_in_their_night_waits_for_the_morning(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 0)
    service.late_in_quiet = lambda at: True
    service.late_clock = lambda: NOW + timedelta(hours=3)
    reply = service.handle_message(_incoming("Is there anything else for today?", "m1"))
    assert reply.held and not reply.text
    assert _rows(core) == [{"kind": "settings", "text": "plain conversational reply", "dedupe_key": "conversation:morning:" + _rows(core)[0]["dedupe_key"].split(":", 2)[2]}]


def test_a_fresh_message_is_answered_at_once(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 0)
    service.late_in_quiet = lambda at: True
    service.late_clock = lambda: NOW + timedelta(minutes=1)
    assert service.handle_message(_incoming("Is there anything else for today?", "m1")).text == "plain conversational reply"
    assert _rows(core) == []


def test_outside_quiet_hours_or_not_wired_it_is_sent(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 0)
    assert service.handle_message(_incoming("Is there anything else for today?", "m1")).text == "plain conversational reply"
    service.late_in_quiet = lambda at: False
    service.late_clock = lambda: NOW + timedelta(hours=3)
    reply = service.handle_message(_incoming("Is there anything else for tomorrow?", "m2"))
    assert not reply.held and reply.text
    assert _rows(core) == []


def test_a_caught_up_done_report_gets_no_stale_reply(core, tmp_path) -> None:  # noqa: F811
    """Live, 2026-12-22: "I am done with the task" was answered in the morning with "I don't see a photo yet", after the task had been verified."""
    from obedience.service import reports_task_done
    service, _model = _service(core, tmp_path, 0)
    service.late_in_quiet = lambda at: True
    service.late_clock = lambda: NOW + timedelta(hours=8)
    reply = service.handle_message(_incoming("I am done with the task", "m1"))
    assert reply.held and not reply.text and _rows(core) == []
    for text in ("What is my task?", "Am I done with the task?", "I'm done, I can't do the task, it hurts", "I am done with work"):
        assert not reports_task_done(text)
