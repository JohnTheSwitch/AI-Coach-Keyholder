"""
claude_ops/service.py

Owner, 2026-12-01 ("Make yourself tools to control and correct things in the system, so you can do things without building a one time
exception for that. Just make yourself something like an api"): Claude's corrections as a small, closed command set.

`cli claude run <command> --arg k=v ... --reason "..." --yes` queues a row in `claude_commands` (this module is its only writer). The running
bot carries it out on its next pass with its own services (Chaster included), through each module's own public method, so every change still
writes its domain event. A command that clears a consequence also raises a finding for Claude's review (as the owner CLI commands do): the
wearer is the operator too, so a command Claude did not give is seen and counts. Unknown commands and bad arguments are refused, never guessed.

Nothing here can touch a lock's time, unlock, or read a secret; the handlers are the modules' existing safe operations.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from uuid import uuid4

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso

from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.claude_ops")

__all__ = ["COMMANDS", "Command", "ClaudeOps", "enqueue", "get_recent_commands", "CommandRefused"]


class CommandRefused(Exception):
    """A handler's way to say no (bad id, already decided): stored as `refused` with the message."""


@dataclass(frozen=True)
class Command:
    name: str
    args: tuple[str, ...]          # required argument names
    clears: bool                   # clears a consequence: raises a finding for Claude's review
    help: str


COMMANDS: dict[str, Command] = {c.name: c for c in (
    Command("note", ("text",), False, "A message from Claude to the wearer ('From Claude')."),
    Command("task-excuse", ("task_id", "outcome"), True, "Cancel an obedience task with no consequence; outcome: plans | health_or_safety | exemption."),
    Command("task-to-plans", ("date",), True, "A training/obedience task that failed as missed on that local date becomes 'I have plans'."),
    Command("finding-clear", ("signal_id",), True, "Close an open detector finding without consequence."),
    # D196 (owner, 2026-12-13): something he wrote before a rule covered it gets the card, with the cost he agreed to. Only his Yes decides.
    Command("caged-offer", ("said_at", "statement", "during", "tokens"), False,
            "Offer the coming-while-locked card for a message he wrote earlier (said_at: ISO with offset; during: locked | exemption; tokens: 1 | 2)."),
    Command("finding-count", ("signal_id",), False, "An open detector finding counts (not explained); it becomes an incident after the usual delay."),
    Command("incident-withdraw", ("incident_id",), True, "Withdraw a confirmed incident (Trust, warning and lines go back)."),
    Command("training-makeup", ("date", "session", "origin"), False, "Put a make-up session on a local date (session e.g. legs_b, upper; origin: the missed day)."),
    Command("training-correct", ("date", "session"), False, "Record a leg day as the other leg session (legs_a / legs_b)."),
    # Owner, 2026-12-06 ("Make the system know about this workout and change everything that would change the behavioral long term").
    Command("training-log", ("at", "line"), False,
            "Sets read from his workout app's screenshot, filed for when they were done (at: ISO with offset, e.g. 2026-11-22T13:50+01:00; "
            "line as after `log `, e.g. `bench 75 5,4`). The current weight follows unless a newer log exists; a past day's raise pays nothing."),
    # Owner, 2026-12-06 ("I don't want an obedience task today, I have a workout"; chose "Workout is today's task").
    Command("training-today", ("session", "origin"), True,
            "Today's workout replaces today's task: an owed full session (origin: the day it was owed from) is made up today, also on a busy "
            "day, and today's task still only planned or an unanswered 'Are you alone right now?' becomes it (proof as usual, mandatory)."),
    Command("training-credit", ("date",), True,
            "A training session the bot never saw done (skipped for no free time, or cancelled for plans or an exemption) counts as done, "
            "from his workout app's screenshot. Earns nothing; a credited session is no longer owed as a make-up."),
    Command("penalty-window-end", (), True, "End the running Penalty Window now."),
    # D240 (live, 2026-12-19: he had already written a later set by hand).
    Command("lines-next", ("assignment_id",), False, "Put this owed set of lines on Chaster now; a sheet there with no photo yet steps aside (still owed)."),
    Command("lines-drop-withdrawn", ("assignment_id",), True, "Drop open lines whose incident was withdrawn (they should never have been assigned)."),
    Command("sleep-score-record", ("night_date", "score", "asleep_hours", "sleep_start"), True,
            "Apple's Sleep Score for the night that ended on night_date, read from his screenshot (asleep_hours e.g. 6.73; sleep_start ISO "
            "with offset, e.g. 2026-12-02T22:23+01:00, or '-')."),
    # D224 (owner, 2026-12-17: "Take all of the rights listed"): Claude sets tasks, raises findings and moves release progress on his records.
    Command("task-assign", ("date", "at", "text"), False,
            "Set him a task for a local date (at: ISO with offset, in his free time; text: what to do and the photo, e.g. '30 push-ups. Photo of "
            "the floor only.'), run like a board task: Chaster, photo, vote, the usual consequences. One a day. Discreet unless he is alone."),
    Command("finding-raise", ("kind", "detail", "facts"), False,
            "Raise a finding the detectors missed (kind: obedience_missed | checkin_noncompliance | contradiction): he is asked to explain, "
            "the judge decides, and Claude may overrule with finding-count / finding-clear. detail: what he is asked about; facts: the evidence."),
    Command("token-adjust", ("delta",), False,
            "Hold back (-1) or bring forward (+1) the token that pays for his release, on his records. Lock time is never touched."),
    # D319 (owner, 2026-12-29): the workouts he did before a lock, and the end of Progressive Conditioning at its start.
    Command("workout-credit", ("kind", "date"), False,
            "A full workout he showed (screenshot) that the bot set no session for counts as one half of the next token's pair (kind: upper | legs; "
            "date: the local day it was done, at most 14 days ago). It adds no points; each half once per token."),
    Command("token-price-reset", (), False,
            "Progressive Conditioning goes back to its start and stays off until he switches it on (`conditioning on`). Only at his word."),
    # D225 (owner, 2026-12-17: "take the exemption right too").
    Command("exemption-shorten", ("exemption_id", "until"), False,
            "Shorten a running NON-health wear exemption on his records (until: ISO with offset, at least 30 minutes from now, before its end). "
            "Never a health one or a hygiene break; he is told the new end and why."),
    # D226 (owner, 2026-12-17: "Take the right to also make the exemption longer").
    Command("exemption-extend", ("exemption_id", "until"), False,
            "Give a running wear exemption more time on his records (health ones too, never a hygiene break; until: ISO with offset, later than "
            "its end, at most 3 days past it). Never because he asked: that goes to the judge. He is told the new end and why."),
    # D229 (owner, 2026-12-17: "pardon me but decide to run the photo check-in now again").
    Command("photo-check", (), False,
            "Send him a photo check-in now (2 hours to answer, the usual rules), e.g. after excusing a missed one. One a day; needs his photo consent."),
    # D233 (owner, 2026-12-17: "I didn't have the alone but busy option before that").
    Command("task-busy", ("task_id",), False,
            "Swap his full-version task that is out (no photo yet) for one he wears while doing other things. Never a training session."),
    # D290 (owner, 2026-12-23: "turn off everything for me until it's better").
    Command("health-break-start", ("what",), False,
            "A health break: tasks, workouts and photo check-ins off, lines wait, the morning report stays and days count. what: what hurts, e.g. neck. "
            "7 days, longer only when he says it still hurts. While one runs, task-assign and photo-check are refused."),
    Command("health-break-end", (), False, "End the running health break (only when he says it is better)."),
    Command("exemption-void", ("exemption_id",), True, "A judge's exemption decline that rested on a system error no longer counts: the next request is judged fresh."),
)}


def enqueue(core: CoreDatabase, *, command: str, args: dict, reason: str, now: datetime) -> str:
    """Called by the CLI. Raises ValueError for an unknown command or missing arguments (nothing is queued)."""
    spec = COMMANDS.get(command)
    if spec is None:
        raise ValueError(f"unknown command {command!r}; known: {', '.join(sorted(COMMANDS))}")
    missing = [a for a in spec.args if not str(args.get(a) or "").strip()]
    if missing:
        raise ValueError(f"{command} needs: {', '.join(missing)}")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("a reason is required")
    cid = str(uuid4())
    apply_transition(core, write=lambda tx, _s: tx.execute(
        "INSERT INTO claude_commands (id, command, args_json, reason, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
        (cid, command, json.dumps(args, ensure_ascii=False), reason[:500], _iso(now))))
    return cid


def get_recent_commands(core: CoreDatabase, limit: int = 20) -> list[dict]:
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT * FROM claude_commands ORDER BY created_at DESC LIMIT ?", (limit,))]


class ClaudeOps:
    """The bot side: `handlers[name](args, reason, now) -> str` (what happened). `review(command, detail, now)` raises the review finding."""

    def __init__(self, core: CoreDatabase, *, handlers: dict[str, Callable[[dict, str, datetime], str]],
                 review: Callable[[str, str, datetime], None] | None = None) -> None:
        self._core = core
        self._handlers = handlers
        self._review = review

    def run_pending(self, now: datetime) -> int:
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM claude_commands WHERE status = 'pending' ORDER BY created_at")]
        for row in rows:
            self._run(row, now)
        return len(rows)

    def _run(self, row: dict, now: datetime) -> None:
        spec, handler = COMMANDS.get(row["command"]), self._handlers.get(row["command"])
        try:
            args = json.loads(row["args_json"] or "{}")
            if spec is None or handler is None:
                raise CommandRefused("this command is not available in this bot")
            result, status = str(handler(args, row["reason"], now))[:500], "done"
        except CommandRefused as exc:
            result, status = str(exc)[:500], "refused"
        except Exception as exc:  # a failing handler never stops the next command
            logger.exception("A Claude command failed: %s", row["command"])
            result, status = f"{type(exc).__name__}: {exc}"[:500], "failed"

        def write(tx: Transaction, _s: object) -> bool:
            return tx.execute("UPDATE claude_commands SET status = ?, result = ?, done_at = ? WHERE id = ? AND status = 'pending'",
                              (status, result, _iso(now), row["id"])).rowcount == 1

        if not apply_transition(self._core, write=write):
            return
        decision("claude_ops", "A Claude command was carried out.", command=row["command"], status=status, result=result, reason=row["reason"])
        if status == "done" and spec is not None and spec.clears and self._review is not None:
            try:
                self._review(row["command"], f"{row['command']} {row['args_json']} ({row['reason']}): {result}", now)
            except Exception:
                logger.exception("The review finding for a Claude command could not be raised.")

    async def loop(self, clock, *, interval_seconds: float = 30.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.run_pending, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The Claude command pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
