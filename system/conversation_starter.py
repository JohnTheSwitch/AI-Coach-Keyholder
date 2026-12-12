"""
system/conversation_starter.py

D188 (owner, 2026-12-12, about another wearer: "Why was there so little interaction between the other wearer and keyholder?", then "Yes, that is a brilliant idea").
The keyholder only ever answered. Now she writes first once a day, in the wearer's free time while the bot runs: one or two sentences that pick up something they
told her (ApplicationService.write_first; the model, with the usual guardrails).

When: the first free moment of their day plus a random 0-60 minutes, fixed per day; if the bot isn't running then, at the next free moment of the same day. Free:
not quiet hours, not the last 45 minutes before them, not work time (on a working day before WORKDAY_START or after its end). Not when either side wrote in the
last 3 hours, not while a check-in waits for their answer, not on a vacation. At most once a day; three failed tries and the day is left.

Owns `conversation_starts` (migration 127). The message goes out as a notification (kind `conversation`).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase, Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction
from schedule_windows.windows import WindowConfig, is_non_working_day

__all__ = ["ConversationStarter", "QUIET_BEFORE", "BEFORE_QUIET_HOURS", "SPREAD", "TRIES_PER_DAY"]

logger = logging.getLogger("ai_coach_keyholder.conversation_starter")

QUIET_BEFORE = timedelta(hours=3)            # nobody wrote for this long
BEFORE_QUIET_HOURS = timedelta(minutes=45)   # nothing new right before they go to sleep
SPREAD = timedelta(minutes=60)
TRIES_PER_DAY = 3


class ConversationStarter:
    def __init__(self, core: CoreDatabase, *, user_id: str, window_config: WindowConfig, write_first: Callable[[datetime], str | None],
                 enabled: Callable[[], bool] = lambda: True, paused: Callable[[datetime], bool] = lambda now: False) -> None:
        """`write_first(now)`: the model's first message, or None. `enabled()`: their `chats` switch. `paused(now)`: a vacation."""
        self._core, self._user, self._cfg = core, user_id, window_config
        self._write, self._enabled, self._paused = write_first, enabled, paused
        self._tries: dict[date, int] = {}

    def tick(self, now: datetime) -> bool:
        """True when a message was queued."""
        day = self._cfg.local(now).date()
        if (not self._free(now) or self._tries.get(day, 0) >= TRIES_PER_DAY or now < self.target(day) or not self._enabled() or self._paused(now)
                or self._sent_on(day) or self._talked_lately(now) or self._check_in_open()):
            return False
        self._tries[day] = self._tries.get(day, 0) + 1
        text = self._write(now)
        if not text or not text.strip():
            return False
        return bool(apply_transition(self._core, write=lambda tx, _s: self._record(tx, day, text.strip(), now)))

    async def loop(self, clock, *, interval_seconds: float = 120.0) -> None:
        """The owner's install, which has no tenant cycle: a tick every two minutes."""
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Writing first failed; it tries again later.")
            await asyncio.sleep(interval_seconds)

    def target(self, day: date) -> datetime:
        """The first free moment of the day plus a random part of SPREAD, the same all day (drawn from the wearer and the date)."""
        offset = int(hashlib.sha256(f"{self._user}:{day.isoformat()}".encode()).hexdigest()[:8], 16) % int(SPREAD.total_seconds() // 60)
        return self._cfg.to_utc(day, self._cfg.end_of_quiet(day)) + timedelta(minutes=offset)

    def _free(self, now: datetime) -> bool:
        local = self._cfg.local(now)
        day, t = local.date(), local.timetz().replace(tzinfo=None)
        if t < self._cfg.end_of_quiet(day) or t >= self._cfg.quiet_start or now >= self._cfg.to_utc(day, self._cfg.quiet_start) - BEFORE_QUIET_HOURS:
            return False
        return is_non_working_day(self._cfg, day) or t < self._cfg.work_start or t >= self._cfg.end_of_work(day)

    def _sent_on(self, day: date) -> bool:
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM conversation_starts WHERE user_id = ? AND local_date = ?", (self._user, day.isoformat())) is not None

    def _talked_lately(self, now: datetime) -> bool:
        """Read-only: the last message either way (the conversation and the bot's notices)."""
        since = _iso(now - QUIET_BEFORE)
        with self._core.transaction() as tx:
            said = tx.fetch_one("SELECT 1 FROM conversation_messages WHERE created_at > ? LIMIT 1", (since,))
            told = tx.fetch_one("SELECT 1 FROM notifications WHERE user_id = ? AND delivered_at > ? LIMIT 1", (self._user, since))
        return said is not None or told is not None

    def _check_in_open(self) -> bool:
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM check_ins WHERE user_id = ? AND status IN ('sent', 'insufficient_pending') LIMIT 1", (self._user,)) is not None

    def _record(self, tx: Transaction, day: date, text: str, now: datetime) -> bool:
        if not tx.execute("INSERT OR IGNORE INTO conversation_starts (user_id, local_date, sent_at, text) VALUES (?, ?, ?, ?)",
                          (self._user, day.isoformat(), _iso(now), text)).rowcount:
            return False
        enqueue_in_transaction(tx, user_id=self._user, kind="conversation", dedupe_key=f"conversation:{day.isoformat()}", text=text, now=now, immediate=True)
        write_event(tx, DomainEvent(event_type="conversation.started", source_module="system", occurred_at=now, payload={"local_date": day.isoformat()}))
        decision("conversation_starter", "The keyholder wrote first today.", local_date=day.isoformat())
        return True
