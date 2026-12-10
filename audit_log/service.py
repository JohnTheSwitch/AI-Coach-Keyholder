"""
audit_log/service.py

Owner, 2026-11-30 ("Is there something else that would deserve more complex logging? If yes make it."). Two append-only records the decision
log (a text file anyone can edit) never kept well enough:

- `operator_actions`: every owner CLI command that is not read-only (who ran it is unknowable on this PC: the wearer and the maintaining AI
  look the same), with its arguments and its exit code. Claude reviews read it (docs/claude_review.md); the weekly review lists it.
- `bot_downtime`: each stretch the bot was off (from the last periodic cycle before a start to the start), and how many open deadlines moved
  because of it. Deadlines move for downtime (owner, 2026-11-10), so switching the PC off is a lever; here it is seen.

Both tables are fingerprinted by the tamper watch, so a row deleted while the bot is off is noticed. Written only here; nothing is ever
updated or deleted. Events: `audit_log.operator_action_recorded`, `audit_log.downtime_recorded`.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.audit_log")

__all__ = ["clean_argv", "record_operator_action", "record_downtime", "get_operator_actions", "get_downtime", "READ_ONLY_COMMANDS"]

# Commands that change nothing: not recorded (a `tamper-review` without --signal-id only lists, and is recorded as such anyway).
READ_ONLY_COMMANDS = frozenset({"list-locks", "extension-config", "coach-status", "penalty-status", "patterns", "economy", "ai-ideas"})
_SECRET_FLAGS = ("token", "password", "secret", "key")


def clean_argv(argv: list[str]) -> list[str]:
    """The arguments with every secret replaced by ***, for the audit log and logs/cli.log."""
    out, hide = [], False
    for a in argv:
        if hide:
            out.append("***")
            hide = False
            continue
        out.append(a)
        if a.startswith("--") and any(s in a.lower() for s in _SECRET_FLAGS):
            hide = True
    return out


def _read_only(command: str, argv: list[str]) -> bool:
    """Owner, 2026-12-01: reads are not actions. `claude status|commands|help` and a `tamper-review` listing (no --signal-id) change nothing;
    anything with `run` or a --signal-id is recorded."""
    if command in READ_ONLY_COMMANDS:
        return True
    if command == "claude":
        return "run" not in argv and any(a in ("status", "commands", "help") for a in argv)
    return command == "tamper-review" and not any(a.startswith("--signal-id") for a in argv)


def record_operator_action(core: CoreDatabase, *, argv: list[str], exit_code: int, now: datetime) -> bool:
    """Never raises: the command already ran; a failure to record is only logged."""
    command = next((a for a in argv if not a.startswith("-")), "")
    if not command or _read_only(command, argv):
        return False
    ident = str(uuid.uuid4())

    def write(tx: Transaction, _s: object) -> None:
        tx.execute("INSERT INTO operator_actions (id, command, argv_json, exit_code, created_at) VALUES (?, ?, ?, ?, ?)",
                   (ident, command, json.dumps(clean_argv(argv)), int(exit_code), _iso(now)))
        write_event(tx, DomainEvent(event_type="audit_log.operator_action_recorded", source_module="audit_log", occurred_at=now,
                                    payload={"id": ident, "command": command, "exit_code": int(exit_code)}))

    try:
        apply_transition(core, write=write)
        return True
    except Exception:
        logger.exception("The owner command could not be recorded in the audit log.")
        return False


def record_downtime(core: CoreDatabase, *, down_since: datetime, back_at: datetime, deadlines_moved: int, now: datetime) -> bool:
    minutes = int((back_at - down_since).total_seconds() // 60)
    if minutes < 5:
        return False
    ident = str(uuid.uuid4())

    def write(tx: Transaction, _s: object) -> None:
        tx.execute("INSERT INTO bot_downtime (id, down_since, back_at, minutes, deadlines_moved, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                   (ident, _iso(down_since), _iso(back_at), minutes, int(deadlines_moved), _iso(now)))
        write_event(tx, DomainEvent(event_type="audit_log.downtime_recorded", source_module="audit_log", occurred_at=now,
                                    payload={"id": ident, "minutes": minutes, "deadlines_moved": int(deadlines_moved)}))

    try:
        apply_transition(core, write=write)
        return True
    except Exception:
        logger.exception("The downtime could not be recorded in the audit log.")
        return False


def get_operator_actions(core: CoreDatabase, lo: str, hi: str) -> list[dict]:
    """Read-only: owner commands recorded in [lo, hi) (UTC ISO)."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT command, argv_json, exit_code, created_at FROM operator_actions WHERE created_at >= ? "
                                              "AND created_at < ? ORDER BY created_at", (lo, hi))]


def get_downtime(core: CoreDatabase, lo: str, hi: str) -> list[dict]:
    """Read-only: stretches the bot was off that ended in [lo, hi) (UTC ISO)."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT down_since, back_at, minutes, deadlines_moved FROM bot_downtime WHERE back_at >= ? "
                                              "AND back_at < ? ORDER BY back_at", (lo, hi))]
