"""
training_only/service.py

Training-only mode (D255, owner 2026-12-20, idea 11; step 7 of the approved order): while he is unlocked, only the training keeps going.

1. The question it answers: is he unlocked now, so that only the training plan runs?
2. State it owns: `training_only_periods` (migration 143), written only here.
3. Interpretation: a period starts when, for SETTLE, the lock search finds no lock of his (`known_unlocked`, the same signal that pauses check-ins) and
   the `training_only` switch is on; it ends at relock (or when the switch goes off). While it runs:
   - training sessions come in a DM and a screenshot of his workout app verifies them (obedience `_give_unlocked`); a missed one costs nothing;
   - Sleep Score, Duolingo, the training log and conversation go on as always;
   - erotic tasks, check-ins and every lock rule are off (no lock: they already wait), tease rewards can't start;
   - a running penalty window is frozen (freeze reason `training_only`) and resumes at relock; owed lines don't grow (unlocked days are paused).
4. Read API: `get_training_only_running(core, user_id)`.
5. Events: `training_only.started`, `training_only.ended` (shown as an effect line).
6. It never adds lock time and never touches the lock; health always goes first.
7. Recovery: an open period survives a restart; the next pass ends it if he is locked again.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback, log_pass_failure
from infrastructure.time_format import iso as _iso
from notifications.queue import enqueue_in_transaction

__all__ = ["TrainingOnly", "get_training_only_running", "FEATURE", "START_TEXT"]

logger = logging.getLogger(__name__)

SETTLE = timedelta(minutes=30)       # unlocked this long first: picking up a new lock right after the old one isn't a mode change
FEATURE = ("training only", "while you're unlocked, only the training plan keeps going")
START_TEXT = ("You're unlocked, so it's training only now: your training sessions come here, and a screenshot of the finished workout in your "
              "app counts. No erotic tasks and no lock rules; owed lines and your penalty window wait until you're locked again.")


def get_training_only_running(core: CoreDatabase, user_id: str) -> bool:
    """Read-only: a training-only period is open. Fails to False."""
    try:
        with core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM training_only_periods WHERE user_id = ? AND ended_at IS NULL", (user_id,)) is not None
    except Exception:
        log_fallback(logger, "Whether training-only mode runs could not be read; taken as not running.")
        return False


class TrainingOnly:
    def __init__(self, core: CoreDatabase, *, user_id: str, unlocked, enabled, freeze, resume, sessions_between) -> None:
        """Ports: `unlocked(now) -> bool` (a lock search found none); `enabled() -> bool` (the switch); `freeze(now) -> window id | None`
        and `resume(window_id, now)` (penalty_engine, reason training_only); `sessions_between(start, end) -> (given, verified)`."""
        self._core, self.user_id = core, user_id
        self._unlocked, self._enabled, self._freeze, self._resume, self._sessions = unlocked, enabled, freeze, resume, sessions_between
        self._since: datetime | None = None

    def running(self, now: datetime | None = None) -> bool:
        return get_training_only_running(self._core, self.user_id)

    def _open(self) -> dict | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM training_only_periods WHERE user_id = ? AND ended_at IS NULL", (self.user_id,))
        return None if row is None else dict(row)

    def tick(self, now: datetime) -> str | None:
        """'started', 'ended' or None."""
        unlocked = bool(self._unlocked(now))
        self._since = (self._since or now) if unlocked else None
        should = unlocked and now - self._since >= SETTLE and bool(self._enabled())
        current = self._open()
        if should and current is None:
            window = self._freeze(now)
            period = str(uuid.uuid4())

            def write(tx: Transaction, _s: object) -> bool:
                if tx.fetch_one("SELECT 1 FROM training_only_periods WHERE user_id = ? AND ended_at IS NULL", (self.user_id,)):
                    return False
                tx.execute("INSERT INTO training_only_periods (id, user_id, started_at, window_id) VALUES (?, ?, ?, ?)",
                           (period, self.user_id, _iso(now), window))
                write_event(tx, DomainEvent(event_type="training_only.started", source_module="training_only", occurred_at=now,
                                            payload={"user_id": self.user_id, "period_id": period, "window_frozen": window is not None}))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="training_only", dedupe_key=f"training_only:start:{period}", now=now,
                                       immediate=True, text=START_TEXT)
                return True

            if apply_transition(self._core, write=write):
                decision("training_only", "Training-only mode started (he is unlocked).", window_frozen=window is not None)
                return "started"
            if window is not None:
                self._resume(window, now)
            return None
        if not should and current is not None and not (unlocked and self._enabled()):
            given, verified = self._sessions(current["started_at"], _iso(now))
            if current["window_id"]:
                self._resume(current["window_id"], now)

            def end(tx: Transaction, _s: object) -> bool:
                done = tx.execute("UPDATE training_only_periods SET ended_at = ?, sessions = ?, verified = ? WHERE id = ? AND ended_at IS NULL",
                                  (_iso(now), given, verified, current["id"])).rowcount
                if done:
                    write_event(tx, DomainEvent(event_type="training_only.ended", source_module="training_only", occurred_at=now,
                                                payload={"user_id": self.user_id, "period_id": current["id"], "sessions": given, "verified": verified,
                                                         "window_frozen": bool(current["window_id"])}))
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="training_only", dedupe_key=f"training_only:end:{current['id']}",
                                           now=now, immediate=True,
                                           text=("Locked again: training only is over and everything runs as before"
                                                 + (f". While you were unlocked you did {verified} of {given} training sessions." if given else ".")))
                return bool(done)

            if apply_transition(self._core, write=end):
                decision("training_only", "Training-only mode ended.", sessions=given, verified=verified)
                return "ended"
        return None

    async def loop(self, *, now, interval_seconds: float = 300.0) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick, now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The training-only pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
