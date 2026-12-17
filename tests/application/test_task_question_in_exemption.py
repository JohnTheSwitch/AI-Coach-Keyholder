"""D219: "What is my task today?" while a wear exemption is in force says there is no daily task and when the exemption ends."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from application.service import ApplicationService
from system.self_report_wiring import exemption_until_reader


class _Svc:
    """Only the attributes `_handle_task_active` reads before the old task path."""

    def __init__(self, tasks, until):
        self.todays_tasks = lambda user_id, now: tasks
        self.exemption_until = until


class _Ctx:
    class user:
        id = "u1"
    now = datetime(2026, 1, 7, 12, 0, tzinfo=timezone.utc)


def _ask(svc) -> str:
    return ApplicationService._handle_task_active(svc, _Ctx()).text


def test_during_an_exemption_it_says_no_task_and_when_it_ends() -> None:
    text = _ask(_Svc([], lambda user_id, now: "Fri 06:49"))
    assert "no daily task while your wear exemption runs" in text and "Fri 06:49" in text
    assert "comes at a moment" not in text


def test_without_an_exemption_the_old_answer_stays() -> None:
    assert "comes at a moment in your free time" in _ask(_Svc([], lambda user_id, now: None))
    assert "comes at a moment in your free time" in _ask(_Svc([], None))


def test_a_failing_reader_falls_back_to_the_old_answer() -> None:
    def broken(user_id, now):
        raise RuntimeError("boom")
    assert "comes at a moment in your free time" in _ask(_Svc([], broken))


def test_tasks_listed_win_over_the_exemption() -> None:
    tasks = [{"kind": "training session (x)", "task": "Leg day.", "state": "in Chaster: more"}]
    text = _ask(_Svc(tasks, lambda user_id, now: "Fri 06:49"))
    assert text.startswith("Today:") and "Leg day." in text


def test_the_reader_reports_only_a_real_exemption(tmp_path, monkeypatch) -> None:
    import exemptions.service as ex
    now = datetime(2026, 1, 7, 12, 0, tzinfo=timezone.utc)
    until = now + timedelta(hours=20)

    class _Cfg:
        pass

    monkeypatch.setattr("system.composition.window_config_from", lambda cfg: type("W", (), {"local": staticmethod(lambda at: at)})())
    for kind, expected in (("exemption", until.strftime("%a %H:%M")), ("hygiene", None)):
        monkeypatch.setattr(ex, "get_opening_for_context",
                            lambda core, user_id, now, clock, k=kind: {"kind": k, "until": clock(until), "overdue": False})
        assert exemption_until_reader(_Cfg(), None)("u1", now) == expected
    monkeypatch.setattr(ex, "get_opening_for_context", lambda core, user_id, now, clock: None)
    assert exemption_until_reader(_Cfg(), None)("u1", now) is None
