"""
gaming/service.py

Gaming mode (D248, owner 2026-12-20: "I also want the model to not be on all the time, so I can play videogames" ... "Do gaming mode" ...
"It has to turn off on it's own after some time. Surely after restart and after some time, like after 2 hours it will turn off by itself.
Plus it could at 1h 45m send me a message asking if I'm still playing and if I don't say yes till the 2 hours it would turn off.").

1. The question it answers: is the owner gaming right now, so the bot must not load the conversation model?
2. State it owns: `gaming_sessions` (migration 136), written only here.
3. Interpretation: none. A session runs for SESSION; ASK_BEFORE its end it asks "Still playing?"; "yes" gives another SESSION from then; no
   answer ends it at `until`. A restart always ends it.
4. Read API: `get_gaming_until(core, now)`.
5. Events: `gaming.started`, `gaming.extended`, `gaming.ended`.
6. It never touches a lock, a deadline or a consequence, and stops nothing deterministic: only the model waits. Messages the model would have
   answered go to the application's answer-later queue (D205) and are answered once it ends.
7. Timeout-bearing state: `until` is absolute; `tick` ends a lapsed session, `recover_gaming_state` ends any session at startup.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import uuid
from datetime import datetime, timedelta

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_pass_failure
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["GamingMode", "get_gaming_until", "recover_gaming_state", "SESSION", "ASK_BEFORE"]

logger = logging.getLogger(__name__)

SESSION = timedelta(hours=2)            # owner, 2026-12-20: "after 2 hours it will turn off by itself"
ASK_BEFORE = timedelta(minutes=15)      # owner, 2026-12-20: "at 1h 45m send me a message asking if I'm still playing"

_ON = re.compile(r"(?:(?:i'?m|i am|start|starting|going) )?(?:gaming|playing games|gaming mode)(?: mode)?(?: on| now)?")
_OFF = re.compile(r"(?:gaming(?: mode)? off|(?:stop|end|done|finished) gaming(?: mode)?|done with gaming|done playing|no more gaming)")
_STILL = re.compile(r"(?:yes|yeah|yep|y)?(?: ?(?:i'?m )?still (?:playing|gaming))?")
_YES_WORDS = re.compile(r"(?:yes|yeah|yep|y)")

ENDED = {
    "off": "Gaming mode off. The model is back; anything that waited gets its answer in a few minutes.",
    "lapsed": "Gaming mode ended (2 hours, no \"still playing\"). The model is back; anything that waited gets its answer in a few minutes.",
    "restart": "Gaming mode ended because the bot restarted. Say `gaming` to turn it on again.",
}


def get_gaming_until(core: CoreDatabase, now: datetime) -> datetime | None:
    """Read-only: when the running gaming session ends, or None when none runs."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT until FROM gaming_sessions WHERE ended_at IS NULL AND until > ? ORDER BY until DESC LIMIT 1", (_iso(now),))
    return None if row is None else _parse_iso(row["until"])


def _end_in_transaction(tx: Transaction, row, *, at: datetime, reason: str, now: datetime) -> None:
    tx.execute("UPDATE gaming_sessions SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL", (_iso(at), reason, row["id"]))
    write_event(tx, DomainEvent(event_type="gaming.ended", source_module="gaming", occurred_at=now,
                                payload={"gaming_session_id": row["id"], "reason": reason}))


def recover_gaming_state(core: CoreDatabase, now: datetime) -> int:
    """Startup: a restart ends every session (owner: "Surely after restart"), with a notice. Returns how many ended."""
    def write(tx: Transaction, _s: object) -> int:
        rows = tx.fetch_all("SELECT id, user_id FROM gaming_sessions WHERE ended_at IS NULL")
        for r in rows:
            _end_in_transaction(tx, r, at=now, reason="restart", now=now)
            enqueue_in_transaction(tx, user_id=r["user_id"], kind="settings", dedupe_key=f"gaming:ended:{r['id']}", text=ENDED["restart"],
                                   now=now, immediate=True)
        return len(rows)

    return apply_transition(core, write=write)


def _said(text: str) -> str:
    t = (text or "").lower().replace("\u2019", "'")
    return re.sub(r"\s+", " ", re.sub(r"[.!?,]+", " ", t)).strip()


class GamingMode:
    def __init__(self, core: CoreDatabase, *, user_id: str, local_clock=None, unload=None, on_end=None) -> None:
        """`local_clock(dt) -> "HH:MM"` for replies; `unload()` frees the GPU at once (best effort); `on_end(now)` answers what waited."""
        self._core = core
        self.user_id = user_id
        self._local = local_clock or (lambda dt: dt.strftime("%H:%M UTC"))
        self._unload = unload
        self._on_end = on_end
        self._answering = threading.Lock()

    def is_on(self, now: datetime) -> bool:
        return get_gaming_until(self._core, now) is not None

    def _open(self, tx: Transaction, now: datetime):
        return tx.fetch_one("SELECT * FROM gaming_sessions WHERE ended_at IS NULL AND until > ? ORDER BY until DESC LIMIT 1", (_iso(now),))

    # ------------------------------------------------------------------ the DM

    def command(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """"gaming" starts it, "gaming off" ends it, "still playing" (or "yes" once asked) keeps it on. None for anything else."""
        if user_id != self.user_id:
            return None
        said = _said(text)
        if not said:
            return None
        if _OFF.fullmatch(said):
            return OutgoingMessage(text=self.end(now))
        if _ON.fullmatch(said):
            return self.start(now)
        if _STILL.fullmatch(said):
            with self._core.transaction() as tx:
                row = self._open(tx, now)
            asked = row is not None and row["asked_at"] is not None
            if row is not None and (asked or not _YES_WORDS.fullmatch(said)):
                return self.keep(now)
        return None

    def start(self, now: datetime) -> OutgoingMessage:
        until = now + SESSION

        def write(tx: Transaction, _s: object) -> bool:
            row = self._open(tx, now)
            if row is not None:
                tx.execute("UPDATE gaming_sessions SET until = ?, asked_at = NULL WHERE id = ?", (_iso(until), row["id"]))
                write_event(tx, DomainEvent(event_type="gaming.extended", source_module="gaming", occurred_at=now,
                                            payload={"gaming_session_id": row["id"], "until": _iso(until)}))
                return False
            gid = str(uuid.uuid4())
            tx.execute("INSERT INTO gaming_sessions (id, user_id, started_at, until) VALUES (?, ?, ?, ?)", (gid, self.user_id, _iso(now), _iso(until)))
            write_event(tx, DomainEvent(event_type="gaming.started", source_module="gaming", occurred_at=now,
                                        payload={"gaming_session_id": gid, "until": _iso(until)}))
            return True

        apply_transition(self._core, write=write)
        decision("gaming", "Gaming mode on: the model waits.", until=_iso(until))
        if self._unload is not None:
            try:
                self._unload()
            except Exception:
                decision("gaming", "The model could not be unloaded at once; Ollama unloads it after its idle time.")
        return OutgoingMessage(
            text=(f"Gaming mode on until {self._local(until)}. The model is off the graphics card: what you write waits and gets its answer "
                  "after. Deadlines, relocks, lines and status work as usual. At 1 h 45 I'll ask if you're still playing."),
            actions=(ActionSpec(action_id="gaming:off:now", label="End gaming mode"),))

    def keep(self, now: datetime) -> OutgoingMessage:
        until = now + SESSION

        def write(tx: Transaction, _s: object) -> bool:
            row = self._open(tx, now)
            if row is None:
                return False
            tx.execute("UPDATE gaming_sessions SET until = ?, asked_at = NULL WHERE id = ?", (_iso(until), row["id"]))
            write_event(tx, DomainEvent(event_type="gaming.extended", source_module="gaming", occurred_at=now,
                                        payload={"gaming_session_id": row["id"], "until": _iso(until)}))
            return True

        if not apply_transition(self._core, write=write):
            return OutgoingMessage(text="Gaming mode isn't on. Say `gaming` to turn it on.")
        decision("gaming", "Gaming mode kept on: still playing.", until=_iso(until))
        return OutgoingMessage(text=f"Gaming mode on until {self._local(until)}.",
                               actions=(ActionSpec(action_id="gaming:off:now", label="End gaming mode"),))

    def end(self, now: datetime) -> str:
        def write(tx: Transaction, _s: object) -> int:
            rows = tx.fetch_all("SELECT id FROM gaming_sessions WHERE ended_at IS NULL AND until > ?", (_iso(now),))
            for r in rows:
                _end_in_transaction(tx, r, at=now, reason="off", now=now)
            return len(rows)

        if not apply_transition(self._core, write=write):
            return "Gaming mode isn't on."
        decision("gaming", "Gaming mode ended early.")
        self._after_end(now)
        return ENDED["off"]

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime):
        if user_id != self.user_id:
            return "That button isn't for you."
        if action == "keep":
            return self.keep(now)
        if action == "off":
            return self.end(now)
        return "That button isn't for you."

    # ------------------------------------------------------------------ the clock

    def tick(self, now: datetime) -> None:
        """Asks "Still playing?" ASK_BEFORE the end, and ends a session whose time ran out (with a notice)."""
        ended: list[str] = []

        def write(tx: Transaction, _s: object) -> None:
            for r in tx.fetch_all("SELECT * FROM gaming_sessions WHERE ended_at IS NULL"):
                until = _parse_iso(r["until"])
                if until <= now:
                    _end_in_transaction(tx, r, at=until, reason="lapsed", now=now)
                    enqueue_in_transaction(tx, user_id=r["user_id"], kind="settings", dedupe_key=f"gaming:ended:{r['id']}",
                                           text=ENDED["lapsed"], now=now, immediate=True)
                    ended.append(r["id"])
                elif r["asked_at"] is None and now >= until - ASK_BEFORE:
                    tx.execute("UPDATE gaming_sessions SET asked_at = ? WHERE id = ?", (_iso(now), r["id"]))
                    enqueue_in_transaction(
                        tx, user_id=r["user_id"], kind="settings", dedupe_key=f"gaming:ask:{r['id']}:{r['until']}", now=now, immediate=True,
                        text=f"Still playing? Gaming mode ends at {self._local(until)} unless you say yes.",
                        actions=(ActionSpec(action_id=f"gaming:keep:{r['id']}", label="Yes, still playing"),
                                 ActionSpec(action_id=f"gaming:off:{r['id']}", label="No, end it")))

        apply_transition(self._core, write=write)
        if ended:
            decision("gaming", "Gaming mode ended by itself.", sessions=len(ended))
        if not self.is_on(now):
            self._after_end(now)                     # also retries what still waits (answer_later_now paces itself)

    def _after_end(self, now: datetime) -> None:
        """What waited is answered on a thread of its own: the model may need minutes to load, and the event loop must not wait for it."""
        if self._on_end is None or not self._answering.acquire(blocking=False):
            return

        def run() -> None:
            try:
                self._on_end(now)
            except Exception:
                logger.exception("What waited during gaming mode could not be answered; the next pass tries again.")
            finally:
                self._answering.release()

        threading.Thread(target=run, name="gaming-answers", daemon=True).start()

    async def loop(self, *, now, interval_seconds: float = 30.0) -> None:
        while True:
            try:
                self.tick(now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The gaming-mode pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
