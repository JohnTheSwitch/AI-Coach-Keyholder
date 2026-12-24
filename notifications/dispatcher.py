"""
notifications/dispatcher.py

Empties the queue through one injected async port, `deliver(Notification) -> DeliveryResult`. A failing notice never stops the next one and nothing here ever
raises out of the loop. It holds no business rule: what a notice says, and whether it may wait for quiet hours, was decided when it was queued.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from notifications.combine import combine

from infrastructure.clock import Clock
from notifications.queue import DeliveryResult, Notification, NotificationQueue

from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.notifications")

__all__ = ["NotificationDispatcher", "notification_loop", "DEFAULT_INTERVAL_SECONDS"]

DEFAULT_INTERVAL_SECONDS = 20
# Owner, 2026-12-01 ("so many notifications from discord at the same time"): one confirmed incident sends five notices within a minute and a half.
# A routine notice waits until the user's queue has been quiet for SETTLE (never longer than MAX_HOLD after it was first seen), then all of it
# goes out as one message. Something he is waiting for (`immediate`) goes at once and takes what is pending along.
SETTLE = timedelta(seconds=45)
MAX_HOLD = timedelta(minutes=3)
# D293 (live, 2026-12-24): the button that starts a plug set came three minutes late, because the notice waited for a model that timed out twice.
# After this long the original goes: a notice with a button, or one they are waiting for, waits less.
VOICE_WITHIN, VOICE_WITHIN_BUTTONS = 60.0, 25.0          # seconds


class NotificationDispatcher:
    def __init__(self, queue: NotificationQueue, *, deliver: Callable[[Notification], Awaitable[DeliveryResult]],
                 is_quiet: Callable[[datetime], bool] = lambda _now: False, settle: timedelta | None = None,
                 label_for: Callable[[str], str | None] | None = None, merge: bool = False) -> None:
        self._queue = queue
        self._deliver = deliver
        self._is_quiet = is_quiet
        self._settle = settle                     # None: deliver as soon as due (tests, and anything wired without it)
        self._label_for = label_for
        self._merge = merge or settle is not None
        self._seen: dict[str, datetime] = {}      # notice id -> first pass that saw it due (memory only: a restart just starts over)
        # D190 (owner, 2026-12-12): `(notice) -> text in the keyholder's own words, or None`. Routine notices only (conversation_engine/voice.py);
        # a failure sends the original. Set by the wiring.
        self.voice: Callable[[Notification], str | None] | None = None

    def _ready_users(self, due: list[tuple[str, str, bool]], now: datetime) -> set[str]:
        for nid, _user, _imm in due:
            self._seen.setdefault(nid, now)
        live = {nid for nid, _u, _i in due}
        self._seen = {k: v for k, v in self._seen.items() if k in live}
        ready = set()
        for user in {u for _n, u, _i in due}:
            mine = [(self._seen[n], imm) for n, u, imm in due if u == user]
            if any(imm for _s, imm in mine) or now - max(s for s, _i in mine) >= self._settle or now - min(s for s, _i in mine) >= MAX_HOLD:
                ready.add(user)
        return ready

    async def run_once(self, now: datetime) -> int:
        """Returns how many notices went out in this pass."""
        try:
            quiet = self._is_quiet(now)
        except Exception:
            logger.exception("Could not read quiet hours; holding routine notices back for now.")
            quiet = True
        delivered = 0
        users = None
        release = getattr(self._queue, "release_stale", None)
        if release is not None:
            try:
                await asyncio.to_thread(release, now)
            except Exception:
                logger.exception("Notices left half-sent could not be put back in the queue; the next pass tries again.")
        if self._settle is not None:
            if quiet:                        # D174: with nothing to send, the pass ended before `claim_due` could mark what it holds
                await asyncio.to_thread(self._queue.mark_held, now)
            users = self._ready_users(await asyncio.to_thread(self._queue.peek_due, now, quiet=quiet), now)
            if not users:
                return 0
        claimed = await asyncio.to_thread(self._queue.claim_due, now, quiet=quiet, user_ids=users)
        if self.voice is not None:
            claimed = [await self._in_her_words(n) for n in claimed]
        groups = combine(claimed, label_for=self._label_for) if self._merge else [(n, [n]) for n in claimed]
        for sent, rows in groups:
            try:
                result = await self._deliver(sent)
            except Exception:
                logger.exception("Delivering a %s notice failed; it stays queued.", sent.kind)
                result = DeliveryResult.UNKNOWN
            for notification in rows:
                await asyncio.to_thread(self._queue.record, notification, result, now)
                self._seen.pop(notification.id, None)
            if result is DeliveryResult.DELIVERED:
                delivered += len(rows)
            else:
                logger.warning("A %s notice was not delivered (%s); retrying later.", sent.kind, result.value)
        return delivered


    async def _in_her_words(self, notification: Notification) -> Notification:
        from dataclasses import replace

        from conversation_engine.voice import voiceable
        if notification.embed is not None or not voiceable(notification.kind, notification.text):
            return notification
        try:
            within = VOICE_WITHIN_BUTTONS if notification.actions or notification.immediate else VOICE_WITHIN
            said = await asyncio.wait_for(asyncio.to_thread(self.voice, notification), timeout=within)
        except TimeoutError:
            logger.warning("The model was too slow to put a %s notice into her words; the original goes.", notification.kind)
            return notification
        except Exception:
            logger.exception("A %s notice could not be put into her words; the original goes.", notification.kind)
            return notification
        return replace(notification, text=said) if said else notification


async def notification_loop(dispatcher: NotificationDispatcher, clock: Clock, *, interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
                            initial_delay_seconds: float = 10.0) -> None:
    await asyncio.sleep(initial_delay_seconds)          # let the Discord client become ready first
    while True:
        try:
            await dispatcher.run_once(clock.now())
        except asyncio.CancelledError:
            raise
        except Exception:
            log_pass_failure(logger, "The notification pass failed; will retry next interval.")
        await asyncio.sleep(interval_seconds)
