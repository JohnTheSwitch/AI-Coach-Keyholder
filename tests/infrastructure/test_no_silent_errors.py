"""D155 (owner, 2026-12-10: "Make sure that everything has sufficient logs for you to know what happened"): a broad `except` that answers with a
safe default and says nothing makes the default look like the truth. Every one must log (log_fallback, logger, decision), raise, or pass the
error on by name; the exceptions below are listed with their reason."""

from __future__ import annotations

import ast
import logging
import pathlib

from infrastructure import pass_errors
from infrastructure.pass_errors import log_fallback

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKIP = {"tests", "hive_mind_receiver", "scripts", "docs", "data", "logs", "windows", ".git"}
LOGS = {"debug", "info", "warning", "error", "exception", "critical", "decision", "_log", "log_fallback", "log_pass_failure", "release_decision",
        "toy_log", "conversation_log", "handleError", "print"}
ALLOWED = {
    "infrastructure/decision_log.py": "the logs themselves: a broken log never stops a decision",
    "infrastructure/pass_errors.py": "the same",
    "notifications/queue.py": "only wraps the log line of a delivery",
    "behavioral_telemetry/research.py": "parses one number; a bad one is simply left out",
    "chaster/emergency_unlock_listener.py": "answers the caller with the problem",
    "chaster/emergency_unlock_provider.py": "returns FAILED with its reason",
    "cli/setup.py": "prints the problem as a setup finding",
    "conversation_engine/engine.py": "reads the stopwatch of a telemetry sample",
    "conversation_engine/ollama_adapter.py": "looks for a phrase in an error body that is logged by the caller",
    "system/model_watch.py": "`_down` logs the change and the start attempt",
    "test_llm.py": "a hand-run script",
}


def _silent(source: str) -> list[int]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ExceptHandler) or (node.type is not None and ast.unparse(node.type) not in ("Exception", "BaseException")):
            continue
        inside = [x for b in node.body for x in ast.walk(b)]
        calls = {x.func.attr if isinstance(x.func, ast.Attribute) else getattr(x.func, "id", "") for x in inside if isinstance(x, ast.Call)}
        passed_on = node.name is not None and any(isinstance(x, ast.Name) and x.id == node.name for x in inside)
        if not (calls & LOGS or passed_on or any(isinstance(x, ast.Raise) for x in inside)):
            found.append(node.lineno)
    return found


def test_no_broad_except_hides_an_error() -> None:
    offenders = []
    for path in ROOT.rglob("*.py"):
        name = path.relative_to(ROOT)
        if name.parts[0] in SKIP or name.as_posix() in ALLOWED:
            continue
        offenders += [f"{name.as_posix()}:{line}" for line in _silent(path.read_text(encoding="utf-8"))]
    assert offenders == [], "log it (infrastructure.pass_errors.log_fallback) or pass the error on"


def test_the_check_itself_sees_one() -> None:
    assert _silent("try:\n    x()\nexcept Exception:\n    y = None\n") == [3]
    assert _silent("try:\n    x()\nexcept Exception as e:\n    y = str(e)\n") == []


def test_a_fallback_is_logged_once_an_hour_with_how_many_were_left_out(caplog, monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(pass_errors.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(pass_errors, "_fallbacks", {})
    log = logging.getLogger("test.fallback")

    def fail() -> None:
        try:
            {}["missing"]
        except Exception:
            log_fallback(log, "The halt could not be read; it counts as halted.")

    with caplog.at_level(logging.WARNING, logger="test.fallback"):
        fail(), fail(), fail()
        assert len(caplog.records) == 1 and caplog.records[0].exc_info is not None
        clock[0] += 3601
        fail()
    assert "(2 more since the last line)" in caplog.records[1].getMessage()
