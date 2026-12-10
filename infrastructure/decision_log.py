"""
infrastructure/decision_log.py

The decision log (owner, 2026-11-10): anyone with access to the files can follow what the system decided and why, without reading the database.

Plain-text files in the log folder, next to bot.log:
  - `decisions.log`: every decision and every domain event after it was committed (incidents, penalty windows, lock decisions and their execution,
    check-in warnings, detector questions and the judge's verdicts, release decisions, ...);
  - `release.log`: only the release (unlock) decisions, including the planned release time. It holds the secret release time, so a wearer who wants
    the surprise should not open it;
  - `model.log`: every exchange with the local model, the whole prompt and the raw answer, so a bad reply can be traced to what the model was given;
  - `conversation.log` (owner, 2026-11-23, the transparency request of 2026-11-10): every DM he sends, every reply, every message the bot
    sends on its own (delivered or failed) and every button he presses, with the button's answer;
  - `toy.log` (owner, 2026-11-23): every session the bot runs on the Deep Diver, and every command it sends to the toy (level, off, pause,
    continue, stop), so what the toy did can be followed second by second;
  - `cli.log` (owner, 2026-12-10, D155): every owner command with its arguments (secrets as ***), its exit code, and its warnings and errors.

D155 (owner, 2026-12-10: "Make sure that everything has sufficient logs for you to know what happened"): a line written while the bot works
for an additional wearer names that wearer's tenant (`about_wearer`, `WearerTag`), in bot.log and in every file here; the owner's lines have
no tag. The CLI is another process: `install_cli_files` appends to the same files, one open and close per line, so it never holds a file the
bot wants to rotate.

Trust scores are never written: a key containing "score" is replaced by "[hidden]".
Writing a line never raises; a broken log never stops a decision.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

__all__ = ["about_wearer", "current_wearer", "WearerTag", "install_cli_files", "CLI_LOGGER", "decision", "release_decision", "log_event", "model_call", "toy_log", "conversation_log", "install_decision_files", "system_version", "log_system_version", "DECISIONS_LOGGER", "RELEASE_LOGGER", "MODEL_LOGGER", "TOY_LOGGER", "CONVERSATION_LOGGER"]

DECISIONS_LOGGER = "ai_coach_keyholder.decisions"
RELEASE_LOGGER = "ai_coach_keyholder.decisions.release"
MODEL_LOGGER = "ai_coach_keyholder.model_calls"
TOY_LOGGER = "ai_coach_keyholder.toy_commands"
CONVERSATION_LOGGER = "ai_coach_keyholder.conversation"
CLI_LOGGER = "ai_coach_keyholder.cli"
_MAX_BYTES = 5 * 1024 * 1024
_BACKUPS = 5

_decisions = logging.getLogger(DECISIONS_LOGGER)
_release = logging.getLogger(RELEASE_LOGGER)
_model = logging.getLogger(MODEL_LOGGER)
_model.propagate = False            # whole prompts are long: they go to model.log only, never into bot.log
_toy = logging.getLogger(TOY_LOGGER)
_toy.propagate = False              # a command every half second: toy.log only, never into bot.log
_conversation = logging.getLogger(CONVERSATION_LOGGER)
_conversation.propagate = False     # whole messages: conversation.log only


_wearer: contextvars.ContextVar[str | None] = contextvars.ContextVar("wearer", default=None)


@contextlib.contextmanager
def about_wearer(tenant_id: str | None) -> Iterator[None]:
    """Every log line written inside names this wearer's tenant; None (the owner) means no tag. Follows `await` and `asyncio.to_thread`."""
    token = _wearer.set(tenant_id)
    try:
        yield
    finally:
        _wearer.reset(token)


def current_wearer() -> str | None:
    return _wearer.get()


class WearerTag(logging.Filter):
    """On a handler: gives each record `%(wearer)s`, "[tenant_...] " or nothing."""

    def filter(self, record: logging.LogRecord) -> bool:
        wearer = _wearer.get()
        record.wearer = f"[{wearer}] " if wearer else ""
        return True


def _clean(value: Any, key: str = "") -> Any:
    if "score" in key.lower():
        return "[hidden]"
    if isinstance(value, dict):
        return {k: _clean(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _line(area: str, what: str, details: dict[str, Any]) -> str:
    text = f"[{area}] {what}"
    cleaned = {k: v for k, v in _clean(details).items() if v is not None and v != ""}
    if cleaned:
        text += " | " + json.dumps(cleaned, ensure_ascii=False, default=str)
    return text


def decision(area: str, what: str, **details: Any) -> None:
    """One line in decisions.log: `area` is the module ("infractions", "check_ins", ...), `what` a plain sentence, `details` the reasoning."""
    try:
        _decisions.info(_line(area, what, details))
    except Exception:  # pragma: no cover - a log line never stops a decision
        pass


def release_decision(what: str, **details: Any) -> None:
    """One line in release.log (and decisions.log)."""
    try:
        _release.info(_line("release", what, details))
    except Exception:  # pragma: no cover
        pass


def log_event(event_type: str, source_module: str, payload: dict[str, Any] | None, occurred_at: Any = None) -> None:
    """A committed domain event, written by the outbox publisher. Release events also go to release.log."""
    details = dict(payload or {})
    if occurred_at is not None:
        details["occurred_at"] = occurred_at
    try:
        line = _line(f"event:{source_module}", event_type, details)
        (_release if event_type.startswith(("release", "release_plan")) else _decisions).info(line)
    except Exception:  # pragma: no cover
        pass


_MODEL_HEALTH: dict = {"ok_at": None, "error_at": None}


def model_health() -> dict:
    """Owner, 2026-11-25 (system/model_watch.py): when the last model call answered and when the last one failed (aware UTC, or None)."""
    return dict(_MODEL_HEALTH)


def model_call(*, model: str, messages: list, tools: list, structured: bool, answer: Any, error: str | None, seconds: float) -> None:
    """One block in model.log: the whole prompt and the raw answer (or the error). No model ever sees a release time or a Trust score, so none is here."""
    try:
        from infrastructure.clock import SystemClock
        _MODEL_HEALTH["error_at" if error else "ok_at"] = SystemClock().now()
    except Exception:  # pragma: no cover
        pass
    try:
        head = f"model={model} seconds={seconds} structured={structured}" + (f" tools={','.join(tools)}" if tools else "") + (f" ERROR={error}" if error else "")
        parts = [f"===== {head}"]
        for m in messages:
            parts.append(f"--- {m.get('role', '?')}" + (f" ({m['tool_name']})" if m.get("tool_name") else ""))
            parts.append(str(m.get("content", "")))
            if m.get("tool_calls"):
                parts.append(json.dumps(m["tool_calls"], ensure_ascii=False, default=str))
        if isinstance(answer, dict):
            parts.append("--- answer")
            parts.append(str(answer.get("content", "")))
            if answer.get("tool_calls"):
                parts.append(json.dumps(answer["tool_calls"], ensure_ascii=False, default=str))
        _model.info(chr(10).join(parts))
    except Exception:  # pragma: no cover
        pass


def toy_log(what: str, **details: Any) -> None:
    """One line in toy.log (owner, 2026-11-23): a toy session or one command sent to the toy."""
    try:
        _toy.info(_line("toy", what, details))
    except Exception:  # pragma: no cover
        pass


def conversation_log(what: str, text: str | None = None, **details: Any) -> None:
    """One entry in conversation.log: what happened ("In", "Reply", "Sent", "Button"), its details, then the whole text on the next lines."""
    try:
        line = _line("dm", what, details)
        _conversation.info(line + ("\n" + str(text) if text else ""))
    except Exception:  # pragma: no cover
        pass


def install_decision_files(log_dir: str | Path) -> None:
    """Attaches the rotating files. Idempotent. Decision lines still reach the main log as well; model exchanges do not."""
    folder = Path(log_dir)
    folder.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(wearer)s%(message)s")
    for logger, name in _FILES:
        path = str((folder / name).resolve())
        if any(isinstance(h, RotatingFileHandler) and getattr(h, "baseFilename", None) == path for h in logger.handlers):
            continue
        handler = RotatingFileHandler(path, maxBytes=_MAX_BYTES, backupCount=_BACKUPS, encoding="utf-8")
        handler.setFormatter(fmt)
        handler.setLevel(logging.INFO)
        handler.addFilter(WearerTag())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


class _AppendEachLine(logging.Handler):
    """Opens, appends and closes for every record: the bot owns and rotates these files, another process must never keep one open."""

    def __init__(self, path: Path) -> None:
        super().__init__(logging.INFO)
        self.path = path

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(self.format(record) + chr(10))
        except Exception:  # pragma: no cover - a log line never stops a command
            self.handleError(record)


def install_cli_files(log_dir: str | Path) -> None:
    """D155: what an owner command decides or sends reaches the same files as the bot's lines (before, a CLI process wrote nothing at all), marked
    `(cli)`; everything from INFO up also goes to cli.log. Warnings still reach the console. Idempotent."""
    folder = Path(log_dir)
    folder.mkdir(parents=True, exist_ok=True)
    top = logging.getLogger("ai_coach_keyholder")
    if any(isinstance(h, _AppendEachLine) for h in top.handlers):
        return
    for logger, name in _FILES:
        handler = _AppendEachLine(folder / name)
        handler.setFormatter(logging.Formatter("%(asctime)s (cli) %(wearer)s%(message)s"))
        handler.addFilter(WearerTag())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    handler = _AppendEachLine(folder / "cli.log")
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(wearer)s%(name)s: %(message)s"))
    handler.addFilter(WearerTag())
    console = logging.StreamHandler()                # without a handler of ours, Python prints warnings itself; with one, it no longer does
    console.setLevel(logging.WARNING)
    top.addHandler(handler)
    top.addHandler(console)
    top.setLevel(logging.INFO)


_FILES = ((_decisions, "decisions.log"), (_release, "release.log"), (_model, "model.log"), (_toy, "toy.log"), (_conversation, "conversation.log"))


def system_version(repo: str | Path) -> dict[str, Any]:
    """Which code is running (owner, 2026-11-12: every log names the version it came from). Read-only `git` queries; never raises, unknown stays
    unknown. `dirty` means files differ from that commit, so the commit alone does not describe the running code."""
    import subprocess

    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=10, check=False)
        except Exception:
            return None
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None

    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": git("rev-parse", "--short=12", "HEAD") or "unknown", "commit_date": git("log", "-1", "--format=%cI") or "unknown",
            "subject": git("log", "-1", "--format=%s") or "unknown", "dirty": None if status is None and git("rev-parse", "HEAD") is None else bool(status)}


def log_system_version(repo: str | Path, **extra: Any) -> dict[str, Any]:
    """One "System started" line in every log file (bot.log, decisions.log, release.log, model.log, toy.log, conversation.log), so each line after it can be tied to code."""
    try:
        details = {**system_version(repo), **extra}
        line = _line("system", "System started.", details)
        _release.info(line)            # reaches release.log, decisions.log and bot.log
        _model.info(line)
        _toy.info(line)
        _conversation.info(line)
        return details
    except Exception:
        logging.getLogger(__name__).debug("The version line could not be written.", exc_info=True)
        return {}
