"""
health_break/service.py

A health break (D290, owner 2026-12-23: "turn off everything for me until it's better", then yes to: tasks, workouts and photo check-ins off,
owed lines wait, the morning report stays and its days still count; it ends when he says so, or after 7 days unless it still hurts).

1. The question it answers: is the wearer on a health break now, and what hurts?
2. State it owns: `health_breaks` (migration 148), written only here.
3. Interpretation: whether his own words say that it is better or still hurts. Only a message that says nothing else ends it; anything longer is asked.
4. Read API: `get_health_break(core, user_id, at)`, `health_break_between_in_transaction(tx, user_id, lo, hi)`.
5. Events: `health_break.started`, `health_break.extended`, `health_break.ended`.
6. It touches no lock, token, Trust or penalty. Each module that stops asks `get_health_break` through the wiring.
7. Timeout-bearing state: `until` is absolute; `tick` asks ASK_BEFORE the end and ends a lapsed break. A restart changes nothing.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_pass_failure
from infrastructure.text import typed
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction

_AILING = r"hurt\w*|pain\w*|aches?|aching|sore\w*|injur\w*|heal(?:ing|ed)?|health break|feeling (?:any )?better|recover\w*"        # D307

__all__ = ["HealthBreak", "PausedOrResting", "get_health_break", "health_break_between_in_transaction", "LENGTH", "ASK_BEFORE"]

logger = logging.getLogger(__name__)

LENGTH = timedelta(days=7)
ASK_BEFORE = timedelta(days=1)

_GOOD = r"(?:better|fine|ok|okay|good|healed)"
_OVER = re.compile(r"(?:end|stop) (?:the |my )?health break|(?:the |my )?health break (?:is )?(?:over|off)")
_NOT_YET = re.compile(r"\b(?:not|no|never|still|bit|little|slightly|hope|hopes|hopefully|until|when|if|once)\b|n't (?:any )?(?:better|fine|ok|okay|good|healed)|isn't|won't")


def get_health_break(core: CoreDatabase, user_id: str, at: datetime) -> dict | None:
    """Read-only: the break running at `at` ({"id", "what", "until"}), or None."""
    with core.transaction() as tx:
        row = _open(tx, user_id, at)
    return None if row is None else dict(row)


def get_last_health_break_end(core: CoreDatabase, user_id: str) -> datetime | None:
    """Read-only (D299): when the wearer's last health break ended, or None."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT MAX(ended_at) AS at FROM health_breaks WHERE user_id = ? AND ended_at IS NOT NULL", (user_id,))
    return None if row is None or row["at"] is None else _parse_iso(row["at"])


def health_break_between_in_transaction(tx: Transaction, user_id: str, lo: str, hi: str) -> bool:
    """Read-only: a break ran at some time in [lo, hi] (ISO strings)."""
    return tx.fetch_one("SELECT 1 FROM health_breaks WHERE user_id = ? AND started_at <= ? AND COALESCE(ended_at, until) > ? LIMIT 1",
                        (user_id, hi, lo)) is not None


def _open(tx: Transaction, user_id: str, at: datetime):
    return tx.fetch_one("SELECT * FROM health_breaks WHERE user_id = ? AND started_at <= ? AND until > ? AND (ended_at IS NULL OR ended_at > ?) "
                        "ORDER BY until DESC LIMIT 1", (user_id, _iso(at), _iso(at), _iso(at)))


def _said(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[.!?,]+", " ", typed(text or "").lower())).strip()


class PausedOrResting:
    """The vacation reader for the parts that also stop on a health break (tasks, spot checks, chores): `is_paused(user_id, at)`."""

    def __init__(self, vacation, core: CoreDatabase) -> None:
        self._vacation, self._core = vacation, core

    def is_paused(self, user_id: str, at: datetime) -> bool:
        return bool(self._vacation.is_paused(user_id, at)) or get_health_break(self._core, user_id, at) is not None


class HealthBreak:
    def __init__(self, core: CoreDatabase, *, user_id: str, local_day=None) -> None:
        """`local_day(dt) -> "Wed 30 Dec"` for the texts."""
        self.report_asked = lambda: True           # D298: False when nothing has to be written (photo check-ins instead)
        self._core = core
        self.user_id = user_id
        self._day = local_day or (lambda dt: f"{dt:%a} {dt.day} {dt:%b}")

    def is_on(self, now: datetime) -> bool:
        return get_health_break(self._core, self.user_id, now) is not None

    # ------------------------------------------------------------------ start and end

    def start(self, what: str, *, reason: str, now: datetime) -> str | None:
        """Starts one for `what` (a word or two, like "neck"); None when one already runs or `what` is empty."""
        what = " ".join((what or "").lower().split())[:40]
        if not what:
            return None
        until, bid = now + LENGTH, str(uuid.uuid4())

        stays = "Only the morning report stays, and your days still count." if self.report_asked() else "Your days still count."
        def write(tx: Transaction, _s: object) -> bool:
            if _open(tx, self.user_id, now) is not None:
                return False
            tx.execute("INSERT INTO health_breaks (id, user_id, what, started_at, until) VALUES (?, ?, ?, ?, ?)",
                       (bid, self.user_id, what, _iso(now), _iso(until)))
            write_event(tx, DomainEvent(event_type="health_break.started", source_module="health_break", occurred_at=now,
                                        payload={"health_break_id": bid, "user_id": self.user_id, "until": _iso(until)}))
            enqueue_in_transaction(
                tx, user_id=self.user_id, kind="settings", dedupe_key=f"health_break:started:{bid}", now=now, immediate=True,
                text=(f"Health break on, because of your {what}. No tasks, no workouts and no photo check-ins, and your owed lines wait without growing. "
                      f"They don't hold your release either. {stays} "
                      f"Tell me \"my {what} is better\" when it is. I ask again in 6 days."),
                actions=(ActionSpec(action_id=f"healthbreak:over:{bid}", label="It's better, end it"),))
            return True

        if not apply_transition(self._core, write=write):
            return None
        decision("health_break", "A health break started.", health_break_id=bid, until=_iso(until), reason=reason)
        return bid

    def end(self, now: datetime) -> str:
        def write(tx: Transaction, _s: object) -> bool:
            row = _open(tx, self.user_id, now)
            if row is None:
                return False
            self._close(tx, row, at=now, reason="better", now=now)
            return True

        if not apply_transition(self._core, write=write):
            return "No health break is running."
        decision("health_break", "The health break ended: it is better.")
        return "Good. The health break is over: tasks, workouts and photo check-ins are back. If it hurts again, stop and tell me."

    def keep(self, now: datetime) -> str:
        until = now + LENGTH

        def write(tx: Transaction, _s: object) -> bool:
            row = _open(tx, self.user_id, now)
            if row is None:
                return False
            tx.execute("UPDATE health_breaks SET until = ?, asked_at = NULL WHERE id = ?", (_iso(until), row["id"]))
            write_event(tx, DomainEvent(event_type="health_break.extended", source_module="health_break", occurred_at=now,
                                        payload={"health_break_id": row["id"], "user_id": self.user_id, "until": _iso(until)}))
            return True

        if not apply_transition(self._core, write=write):
            return "No health break is running."
        decision("health_break", "The health break goes on: it still hurts.", until=_iso(until))
        return f"Then it goes on until {self._day(until)}. Please have a doctor look at it if it isn't getting better."

    @staticmethod
    def _close(tx: Transaction, row, *, at: datetime, reason: str, now: datetime) -> None:
        tx.execute("UPDATE health_breaks SET ended_at = ?, end_reason = ? WHERE id = ? AND ended_at IS NULL", (_iso(at), reason, row["id"]))
        write_event(tx, DomainEvent(event_type="health_break.ended", source_module="health_break", occurred_at=now,
                                    payload={"health_break_id": row["id"], "user_id": row["user_id"], "reason": reason}))

    # ------------------------------------------------------------------ the DM

    def command(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """Only while a break runs. "My neck is better" ends it; the same inside a longer message is asked about (once a day) and the message
        goes on as usual; "still hurts" after the question keeps it."""
        if user_id != self.user_id:
            return None
        row = get_health_break(self._core, user_id, now)
        said = _said(text)
        if row is None or not said:
            return None
        what = re.escape(row["what"])
        if _OVER.fullmatch(said) or re.fullmatch(rf"(?:my )?{what}(?: is|'s| feels)?(?: all| much| completely| fully)? {_GOOD}(?: now| again)?", said):
            return OutgoingMessage(text=self.end(now))
        if row["asked_at"] is not None and re.fullmatch(rf"(?:no |yes )?(?:it|(?:my )?{what})? ?still hurts(?: me)?", said):
            return OutgoingMessage(text=self.keep(now))
        near = re.search(rf"\b{what}\b(?P<rest>.{{0,30}}?)\b(?:{_GOOD}|(?:doesn't|does not|stopped) hurt(?:ing)?)\b", said)
        if near is not None and not _NOT_YET.search(said[max(0, near.start() - 20):near.end() + 25].replace("does not hurt", "").replace("doesn't hurt", "")):
            apply_transition(self._core, write=lambda tx, _s: self._ask(tx, row, now, key=f"said:{now.date().isoformat()}"))
        return None

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        row = get_health_break(self._core, user_id, now) if user_id == self.user_id else None
        if row is None or row["id"] != row_id:
            return "That health break is already over."
        return self.end(now) if action == "over" else self.keep(now)

    def morning_question(self, now: datetime) -> str | None:
        """Added to the morning report's question while a break runs."""
        row = get_health_break(self._core, self.user_id, now)
        return None if row is None else f"And how is your {row['what']} today?"

    def tone(self, now: datetime) -> str | None:
        """What the model is told while a break runs."""
        row = get_health_break(self._core, self.user_id, now)
        return None if row is None else (
            f"The wearer is on a health break because of their {row['what']}. Tasks, workouts and photo check-ins are off by agreement and nothing is "
            "missed or owed because of it. Do not ask for, suggest or tease about any workout, task, posture, restraint or anything around "
            "the neck. Be kind about it. Do not ask how it is or bring it up yourself: they say so when it changes. Answer kindly when they mention it.")

    def brings_it_up(self, text: str, now: datetime) -> bool:
        """D307: whether a text she starts herself speaks of what hurts, or of pain or health at all, while a break runs."""
        row = get_health_break(self._core, self.user_id, now)
        return row is not None and re.search(rf"\b(?:{re.escape(row['what'])}|{_AILING})\b", text, re.IGNORECASE) is not None

    def without_asking(self, reply: str, their_text: str, now: datetime) -> str:
        """D307: a reply without a question about what hurts, unless their own message spoke of it."""
        row = get_health_break(self._core, self.user_id, now)
        if row is None or re.search(rf"\b(?:{re.escape(row['what'])}|{_AILING})\b", their_text or "", re.IGNORECASE):
            return reply
        asks = re.compile(rf"\b{re.escape(row['what'])}\b[^.!?]*\?", re.IGNORECASE)
        if asks.search(reply) is None:
            return reply
        kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+", reply) if asks.search(s) is None).strip()
        return kept or "Mm. Noted."

    # ------------------------------------------------------------------ the clock

    def _ask(self, tx: Transaction, row, now: datetime, *, key: str) -> None:
        enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"health_break:ask:{row['id']}:{key}", now=now,
                               text=f"How is your {row['what']}? Is it better, or does it still hurt? If you don't answer, the health break ends "
                                    f"on {self._day(_parse_iso(row['until']))}.",
                               actions=(ActionSpec(action_id=f"healthbreak:over:{row['id']}", label="It's better, end it"),
                                        ActionSpec(action_id=f"healthbreak:keep:{row['id']}", label="It still hurts")))

    def tick(self, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> list[str]:
            ended = []
            for r in tx.fetch_all("SELECT * FROM health_breaks WHERE user_id = ? AND ended_at IS NULL", (self.user_id,)):
                until = _parse_iso(r["until"])
                if (r["asked_at"] is None and until - ASK_BEFORE <= now < until and tx.fetch_one(
                        "SELECT 1 FROM training_only_periods WHERE user_id = ? AND ended_at IS NULL", (self.user_id,)) is not None):
                    # D310: unlocked, he is left alone, so the question and the end wait until he is locked again.
                    tx.execute("UPDATE health_breaks SET until = ? WHERE id = ?", (_iso(until + ASK_BEFORE), r["id"]))
                    continue
                if until <= now:
                    self._close(tx, r, at=until, reason="lapsed", now=now)
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"health_break:ended:{r['id']}", now=now,
                                           text=f"The health break is over, so tasks, workouts and photo check-ins are back. If your {r['what']} still "
                                                "hurts, tell me before you do anything.")
                    ended.append(r["id"])
                elif r["asked_at"] is None and now >= until - ASK_BEFORE:
                    tx.execute("UPDATE health_breaks SET asked_at = ? WHERE id = ?", (_iso(now), r["id"]))
                    self._ask(tx, r, now, key=r["until"])
            return ended

        for bid in apply_transition(self._core, write=write):
            decision("health_break", "The health break ended by itself.", health_break_id=bid)

    async def loop(self, *, now, interval_seconds: float = 60.0) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick, now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The health-break pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
