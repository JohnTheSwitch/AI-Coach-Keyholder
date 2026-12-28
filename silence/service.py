"""
silence/service.py

A wearer who stops writing (D312, owner 2026-12-28: "after 2 days without a word, the bot stops new tasks, check-ins and punishments for that
wearer. It sends one kind message, tells you, and carries on once they write. The lock stays closed").

1. The question it answers: has this wearer gone silent, so that nothing is asked of them and nothing counts against them now?
2. State it owns: `wearer_heard` and `silence_breaks` (migration 152), written only here.
3. Additional wearers only. Never the owner, never while they wear no lock.
4. Read API: `is_on(user_id, at)`, `covers(user_id, start, end)`, `silence_between_in_transaction(tx, user_id, lo, hi)`.
5. Events: `silence.started`, `silence.ended`.
6. It touches no lock, token, Trust or penalty: the parts that stop ask it through the wiring. No release opens while it runs.
7. Timeout-bearing state: none; `heard_at` is absolute, so a restart changes nothing. Time the bot itself was off for a day or more isn't silence.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["Silence", "silence_between_in_transaction", "SILENT_AFTER"]

logger = logging.getLogger(__name__)

SILENT_AFTER = timedelta(days=2)
LONG_DOWNTIME = timedelta(hours=24)            # a night with the PC off is ordinary; a day or more without a bot is no silence of theirs
WELCOME_FOR = timedelta(hours=2)

ASK = ("I haven't heard from you for two days, so I'm not asking anything of you for now: no tasks, no check-ins, and nothing counts against you. "
       "Your lock stays as it is. Is everything all right? One word is enough, and we go on from there.")
BACK = "Good to hear from you. Tasks and check-ins are back from now on. Nothing from the days you were quiet counts against you."


def silence_between_in_transaction(tx: Transaction, user_id: str, lo: str, hi: str) -> bool:
    """Read-only: a silence ran at some time in [lo, hi] (ISO strings)."""
    return tx.fetch_one("SELECT 1 FROM silence_breaks WHERE user_id = ? AND started_at <= ? AND (ended_at IS NULL OR ended_at > ?) LIMIT 1",
                        (user_id, hi, lo)) is not None


class Silence:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime], unlocked: Callable[[datetime], bool] = lambda now: False,
                 not_yet: Callable[[datetime], bool] = lambda now: False, tell_owner: Callable[[str, str], None] | None = None) -> None:
        self._core = core
        self.user_id = user_id
        self._local = local
        self._unlocked = unlocked
        self.not_yet = not_yet
        self._tell_owner = tell_owner
        self.on_end: Callable[[datetime, datetime], object] | None = None       # (started, now): open questions get their time back

    # ------------------------------------------------------------------ reads

    def is_on(self, user_id: str, at: datetime) -> bool:
        if user_id != self.user_id:
            return False
        with self._core.transaction() as tx:
            return silence_between_in_transaction(tx, user_id, _iso(at), _iso(at))

    def covers(self, user_id: str, start: datetime, end: datetime) -> bool:
        """[start, end) lies entirely inside one silence."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM silence_breaks WHERE user_id = ? AND started_at <= ? AND (ended_at IS NULL OR ended_at >= ?) LIMIT 1",
                                (user_id, _iso(start), _iso(end))) is not None

    def tone(self, now: datetime) -> str | None:
        """What the model is told when they are just back."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT 1 FROM silence_breaks WHERE user_id = ? AND ended_at > ? LIMIT 1", (self.user_id, _iso(now - WELCOME_FOR)))
        return None if row is None else (
            "The wearer has just written again after several days of silence. Be glad and kind. Do not scold, do not ask them to account for the silence "
            "and do not list anything missed: nothing from those days counts.")

    # ------------------------------------------------------------------ a sign of them

    def heard(self, at: datetime, now: datetime | None = None) -> None:
        """They wrote or pressed something at `at`. Ends a running silence. Never raises: it stands in front of every message."""
        now = now or at
        try:
            def write(tx: Transaction, _s: object):
                tx.execute("INSERT INTO wearer_heard (user_id, heard_at) VALUES (?, ?) ON CONFLICT (user_id) DO UPDATE SET heard_at = excluded.heard_at "
                           "WHERE excluded.heard_at > wearer_heard.heard_at", (self.user_id, _iso(at)))
                row = tx.fetch_one("SELECT * FROM silence_breaks WHERE user_id = ? AND ended_at IS NULL", (self.user_id,))
                if row is None:
                    return None
                tx.execute("UPDATE silence_breaks SET ended_at = ? WHERE id = ?", (_iso(now), row["id"]))
                write_event(tx, DomainEvent(event_type="silence.ended", source_module="silence", occurred_at=now,
                                            payload={"silence_id": row["id"], "user_id": self.user_id}))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"silence:ended:{row['id']}", now=now, immediate=True, text=BACK)
                return dict(row)

            ended = apply_transition(self._core, write=write)
        except Exception:
            log_fallback(logger, "That the wearer was heard from could not be saved; the message is handled as usual.")
            return
        if ended is None:
            return
        decision("silence", "The wearer wrote again: everything goes on.", silence_id=ended["id"])
        if self.on_end is not None:
            try:
                self.on_end(_parse_iso(ended["started_at"]), now)
            except Exception:
                logger.exception("Open questions could not get their time back after a silence.")
        self._owner(f"silence:ended:{ended['id']}", "wrote again. Tasks and check-ins go on.")

    # ------------------------------------------------------------------ the clock

    def tick(self, now: datetime) -> None:
        last = self._last_sign()
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM silence_breaks WHERE user_id = ? AND ended_at IS NULL", (self.user_id,))
        if row is not None:
            if last is not None and last > _parse_iso(row["started_at"]):          # e.g. a task's photo sent in Chaster
                self.heard(last, now)
            return
        if last is None or now - last - self._bot_away(last, now) < SILENT_AFTER or self._unlocked(now) or self.not_yet(now):
            return
        sid = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM silence_breaks WHERE user_id = ? AND ended_at IS NULL", (self.user_id,)) is not None:
                return False
            tx.execute("INSERT INTO silence_breaks (id, user_id, last_heard, started_at) VALUES (?, ?, ?, ?)", (sid, self.user_id, _iso(last), _iso(now)))
            write_event(tx, DomainEvent(event_type="silence.started", source_module="silence", occurred_at=now,
                                        payload={"silence_id": sid, "user_id": self.user_id, "last_heard": _iso(last)}))
            enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"silence:started:{sid}", now=now, text=ASK)
            return True

        if apply_transition(self._core, write=write):
            decision("silence", "Nothing from the wearer for two days: tasks, check-ins and punishments wait until they write.", silence_id=sid, last_heard=_iso(last))
            here = self._local(last)
            self._owner(f"silence:started:{sid}", f"hasn't written since {here:%A} {here.day} {here:%B}. I stopped tasks, check-ins and punishments and asked once "
                                                  "whether everything is all right. The lock stays closed. It goes on when they write.")

    def _last_sign(self) -> datetime | None:
        """The latest thing that came from them: a message, a button, a check-in's answer or photo, a task's photo."""
        with self._core.transaction() as tx:
            found = [tx.fetch_one(sql, args)["at"] for sql, args in (
                ("SELECT MAX(heard_at) AS at FROM wearer_heard WHERE user_id = ?", (self.user_id,)),
                ("SELECT MAX(created_at) AS at FROM conversation_messages WHERE role = 'user'", ()),
                ("SELECT MAX(responded_at) AS at FROM check_ins WHERE user_id = ?", (self.user_id,)),
                ("SELECT MAX(submitted_at) AS at FROM obedience_tasks WHERE user_id = ?", (self.user_id,)))]
        return max((_parse_iso(at) for at in found if at), default=None)

    def _bot_away(self, since: datetime, now: datetime) -> timedelta:
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT down_since, back_at FROM bot_downtime WHERE back_at > ?", (_iso(since),))
        away = timedelta()
        for r in rows:
            span = min(now, _parse_iso(r["back_at"])) - max(since, _parse_iso(r["down_since"]))
            away += span if span >= LONG_DOWNTIME else timedelta()
        return away

    def _owner(self, key: str, text: str) -> None:
        if self._tell_owner is not None:
            try:
                self._tell_owner(key, text)
            except Exception:
                logger.exception("The owner could not be told about a silent wearer.")
