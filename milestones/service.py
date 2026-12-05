"""
milestones/service.py

D116 (owner, 2026-12-05, "On for me too"): a picture card when the wearer reaches a milestone: 7, 14, 30, 60 and 100 days in the current
lock, and 10, 25 and 50 tasks done (passed and verified). Each wearer can switch them off (`milestones off`, features/).

Only the highest milestone reached and not sent yet goes out, so a first run or a long downtime never sends a pile of cards. The
notification's dedupe key (`milestone:lock:<lock id>:<days>`, `milestone:tasks:<count>`) is the record of what was sent, so this module owns
no table. Nothing here reads or shows Trust, tokens or anything about the release.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from application.models import EmbedSpec
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_pass_failure
from notifications.queue import enqueue_in_transaction

logger = logging.getLogger("ai_coach_keyholder.milestones")

__all__ = ["Milestones", "LOCK_DAYS", "TASKS_DONE", "get_tasks_done"]

LOCK_DAYS = (7, 14, 30, 60, 100)
TASKS_DONE = (10, 25, 50)
_LOCK_LINES = {
    7: "A week in this lock. Keep going.",
    14: "Two weeks in this lock. This is where it starts to mean something.",
    30: "A month in this lock. Well kept.",
    60: "Two months in this lock. That's real obedience.",
    100: "A hundred days in this lock. Few get here.",
}
_TASK_LINES = {
    10: "Ten tasks done and verified.",
    25: "Twenty-five tasks done and verified. You're learning.",
    50: "Fifty tasks done and verified. That's a habit now.",
}


def get_tasks_done(core: CoreDatabase, user_id: str) -> int:
    """Read-only: the wearer's daily tasks that passed (verified, or credited by the owner)."""
    with core.transaction() as tx:
        return int(tx.fetch_one("SELECT COUNT(*) AS n FROM obedience_tasks WHERE user_id = ? AND status = 'passed'", (user_id,))["n"])


class Milestones:
    def __init__(self, core: CoreDatabase, *, user_id: str, lock_days: Callable[[datetime], tuple[str, float] | None] | None,
                 tasks_done: Callable[[], int] | None, on: Callable[[], bool]) -> None:
        """`lock_days(now)`: (lock id, days in it) while the wearer is known to be locked, else None. `on()`: the feature switch."""
        self._core, self.user_id = core, user_id
        self._lock_days, self._tasks_done, self._on = lock_days, tasks_done, on

    def tick(self, now: datetime) -> list[str]:
        """The milestones sent this pass (dedupe keys)."""
        try:
            if not self._on():
                return []
        except Exception:
            logger.exception("The milestones switch could not be read; nothing is sent.")
            return []
        due: list[tuple[str, str, int, str, str]] = []
        lock = self._lock_days(now) if self._lock_days is not None else None
        if lock is not None:
            lock_id, days = lock
            reached = [n for n in LOCK_DAYS if days >= n]
            if reached:
                n = max(reached)
                due.append((f"milestone:lock:{lock_id}:{n}", "lock_days", n, "DAYS LOCKED", _LOCK_LINES[n]))
        if self._tasks_done is not None:
            count = self._tasks_done()
            reached = [n for n in TASKS_DONE if count >= n]
            if reached:
                n = max(reached)
                due.append((f"milestone:tasks:{n}", "tasks_done", n, "TASKS DONE", _TASK_LINES[n]))
        sent = []
        for key, kind, n, unit, line in due:
            text = f"\U0001F3C5 Milestone: {line}"
            embed = EmbedSpec(title="\U0001F3C5 Milestone", description=line, color="gold",
                              card={"type": "milestone", "number": str(n), "unit": unit, "line": line})

            def write(tx: Transaction, _s: object, key=key, kind=kind, n=n, text=text, embed=embed) -> bool:
                if not enqueue_in_transaction(tx, user_id=self.user_id, kind="milestone", dedupe_key=key, text=text, now=now, embed=embed):
                    return False
                write_event(tx, DomainEvent(event_type="milestones.reached", source_module="milestones", occurred_at=now,
                                            payload={"user_id": self.user_id, "milestone": kind, "value": n}))
                return True

            if apply_transition(self._core, write=write):
                decision("milestones", "A milestone card was queued.", milestone=kind, value=n)
                sent.append(key)
        return sent

    async def loop(self, clock, *, interval_seconds: float = 900.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The milestones pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
