"""
system/release_offer.py

D279 (owner, 2026-12-23, after a release opened while its wearer was out all afternoon): a due release is no longer opened by itself. It is
offered, and the wearer starts it when it suits them, within START_WITHIN. The token is spent only at the start; an offer that runs out costs
nothing and comes again. Every gate of the release still applies at the start (system/release_tick.py); only the hour is theirs.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Callable
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from notifications.queue import enqueue_in_transaction, withdraw_in_transaction

logger = logging.getLogger("ai_coach_keyholder.release_offer")

__all__ = ["ReleaseOffers", "START_WITHIN", "OPENS_WITHIN", "says_start"]

START_WITHIN = timedelta(hours=12)
OPENS_WITHIN = timedelta(minutes=30)          # a start that could not be carried out by then is taken back; it never opens much later by surprise
_LATE = timedelta(minutes=5)                  # as messaging/late.py: words sent while the bot was off open nothing
_START = re.compile(r"(?:(?:ok|okay|yes|please|hi|hey|sir|mistress|now)[\s,.!]+)*(?:(?:can|could|may) (?:i|you)(?: please)? |i(?:'d| would)? (?:want|like) to |i'm ready to |let's )?"
                    r"(?:please )?(?:start|begin|open|use|take|cash in) (?:my|the) release(?: right)?(?: now)?(?:[\s,]+(?:please|sir|mistress))*", re.IGNORECASE)

_LONGER = timedelta(hours=2)                 # a shorter move of the end isn't worth a message

# D330 (live, 2026-12-31): the same unused release, offered every evening, read like a new one each time.
SAME = "This is the same release I offered before, not an extra one. "

OPENING = "Starting your release now. Your lock opens in a minute or two."
RAN_OUT = "You didn't start your release, and that's fine: your token is still yours. I'll offer it again."
LONGER = "Your release still waits for you, and there is more time: start it when it suits you, until **{until}**."
HELD = "Your release is on hold for now, so it can't start yet. Your token is still yours. Ask me what holds your release to see why."
NOT_NOW = "Your lock is open already, or it opened only a short while ago, so your release can't start yet. It's still waiting for you; try again a little later."
STUCK = "I couldn't open your lock for your release. Your token is still yours. Start it again when you're ready."
GONE = "That release isn't waiting any more. If you still have a token, I'll offer it again."
LATE = "You wrote that a while ago, so I didn't open anything. If you want to start your release now, tell me again."


# D326 (live, 2026-12-30): "don't start my release", written after a start, went to the model, which answered as if it were a plea.
_DONT = re.compile(r"\b(?:don't|do not|dont|please don't|not) (?:please )?(?:start|begin|open|use) (?:my|the) release\b", re.IGNORECASE)
KEPT = "All right, nothing opens. Your token is still yours, and your release waits for you until **{until}**. If you don't start it by then, I'll offer it again."


def says_dont(text: str) -> bool:
    return isinstance(text, str) and _DONT.search(re.sub(r"\s+", " ", text.replace("\u2019", "'"))) is not None


# D328 (live, 2026-12-30): a request to use the token went to the model, which said no. Asking is answered here; only a start starts it.
_ASKS = re.compile(r"\b(?:may|can|could) i (?:please )?(?:(?:use|spend|cash in) (?:my|the|a) (?:release )?token|(?:have|start|take|use) (?:my|the|a) release)\b", re.IGNORECASE)
YOURS = "You don't need my permission: your release is ready and yours to start. Press **Start my release**, or write \"start my release\", any time until **{until}**."


def asks_for_it(text: str) -> bool:
    return isinstance(text, str) and _ASKS.search(re.sub(r"\s+", " ", text)) is not None


def says_start(text: str) -> bool:
    return isinstance(text, str) and _START.fullmatch(re.sub(r"\s+", " ", text.replace("\u2019", "'")).strip(" .!?")) is not None


class ReleaseOffers:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime], now: Callable[[], datetime]) -> None:
        self._core, self.user_id, self._local, self._now = core, user_id, local, now
        self.clock_now = now
        self.busy: Callable[[datetime], bool] = lambda now: False         # the lock is open already, or the last lock action is too recent

    # ------------------------------------------------------------------ reads

    def current(self):
        """The open offer of a release still planned, or None."""
        with self._core.transaction() as tx:
            return self._current(tx)

    def _current(self, tx: Transaction):
        return tx.fetch_one("SELECT o.* FROM release_offers o JOIN release_plans p ON p.id = o.plan_id AND p.status = 'planned' "
                            "WHERE o.user_id = ? AND o.closed_at IS NULL", (self.user_id,))

    def waiting(self, now: datetime) -> bool:
        row = self.current()
        return row is not None and row["started_at"] is None and now < parse_iso(row["ends_at"])

    def just_started(self, now: datetime) -> bool:
        """The wearer started a release moments ago: the executor lets it through at any hour (they chose it)."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT started_at FROM release_offers WHERE user_id = ? AND started_at IS NOT NULL ORDER BY started_at DESC LIMIT 1", (self.user_id,))
        return row is not None and timedelta(0) <= now - parse_iso(row["started_at"]) <= OPENS_WITHIN + _LATE

    def _until(self, row, now: datetime) -> str:
        end, today = self._local(parse_iso(row["ends_at"])), self._local(now).date()
        return end.strftime("%H:%M") + ("" if end.date() == today else " tomorrow" if (end.date() - today).days == 1 else end.strftime(" on %d %b"))

    # ------------------------------------------------------------------ the release tick

    def offer(self, now: datetime) -> bool:
        def write(tx: Transaction, _s: object) -> bool:
            plan = tx.fetch_one("SELECT id FROM release_plans WHERE user_id = ? AND status = 'planned'", (self.user_id,))
            if plan is None:
                return False
            tx.execute("UPDATE release_offers SET closed_at = ?, outcome = 'held' WHERE user_id = ? AND closed_at IS NULL", (_iso(now), self.user_id))
            again = tx.fetch_one("SELECT 1 FROM release_offers WHERE user_id = ? AND plan_id = ? LIMIT 1", (self.user_id, plan["id"])) is not None
            row = {"id": str(uuid4()), "ends_at": _iso(now + START_WITHIN)}
            tx.execute("INSERT INTO release_offers (id, user_id, plan_id, offered_at, ends_at) VALUES (?, ?, ?, ?, ?)",
                       (row["id"], self.user_id, plan["id"], _iso(now), row["ends_at"]))
            enqueue_in_transaction(tx, user_id=self.user_id, kind="release", dedupe_key=f"release:offer:{row['id']}", now=now, immediate=True,
                                   actions=(ActionSpec(action_id=f"release:start:{row['id']}", label="Start my release", style="success"),),
                                   text=("Your release is ready, and you choose when it starts. " + (SAME if again else "") + "Press **Start my release** when it suits you, any time until "
                                         f"**{self._until(row, now)}**. Your lock stays closed and your token isn't spent until you do. If it doesn't suit you at "
                                         "all, just leave it: you keep the token and I'll offer it again."))
            return True

        done = bool(apply_transition(self._core, write=write))
        if done:
            decision("release", "Release offered: the wearer starts it within 12 hours.")
        return done

    def close(self, outcome: str, now: datetime, *, tell: str | None = None) -> bool:
        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT id FROM release_offers WHERE user_id = ? AND closed_at IS NULL", (self.user_id,))
            if row is None:
                return False
            tx.execute("UPDATE release_offers SET closed_at = ?, outcome = ? WHERE id = ?", (_iso(now), outcome, row["id"]))
            unseen = withdraw_in_transaction(tx, f"release:offer:{row['id']}")
            withdraw_in_transaction(tx, f"release:offer_longer:{row['id']}")
            if tell is not None and not unseen:
                enqueue_in_transaction(tx, user_id=self.user_id, kind="release", dedupe_key=f"release:offer_{outcome}:{row['id']}", now=now, text=tell)
            return True

        return bool(apply_transition(self._core, write=write))

    def say_longer(self, now: datetime) -> None:
        """D314: the end moved because the bot was off (infractions/signals.extend_for_downtime); the wearer is told the new one, once."""
        def write(tx: Transaction, _s: object) -> None:
            row = self._current(tx)
            if row is None or parse_iso(row["ends_at"]) - parse_iso(row["offered_at"]) < START_WITHIN + _LONGER:
                return
            key = f"release:offer_longer:{row['id']}"
            if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                return
            end = self._local(parse_iso(row["ends_at"]))
            enqueue_in_transaction(tx, user_id=self.user_id, kind="release", dedupe_key=key, now=now, text=LONGER.format(until=end.strftime("%H:%M on %A")),
                                   actions=(ActionSpec(action_id=f"release:start:{row['id']}", label="Start my release", style="success"),))

        apply_transition(self._core, write=write)

    def take_back_start(self, now: datetime) -> None:
        """A start that could not be carried out: the offer waits again, with at least an hour left, and they are told."""
        def write(tx: Transaction, _s: object) -> None:
            row = tx.fetch_one("SELECT * FROM release_offers WHERE user_id = ? AND closed_at IS NULL AND started_at IS NOT NULL", (self.user_id,))
            if row is None:
                return
            ends = max(parse_iso(row["ends_at"]), now + timedelta(hours=1))
            tx.execute("UPDATE release_offers SET started_at = NULL, ends_at = ? WHERE id = ?", (_iso(ends), row["id"]))
            enqueue_in_transaction(tx, user_id=self.user_id, kind="release", dedupe_key=f"release:offer_stuck:{row['id']}:{row['started_at']}", now=now, immediate=True,
                                   text=STUCK, actions=(ActionSpec(action_id=f"release:start:{row['id']}", label="Start my release", style="success"),))

        apply_transition(self._core, write=write)

    # ------------------------------------------------------------------ the wearer

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        if user_id != self.user_id or action != "start":
            return GONE
        return self._start(row_id, now)

    def _start(self, row_id: str | None, now: datetime) -> str:
        busy = self.busy(now)

        def write(tx: Transaction, _s: object) -> str:
            row = self._current(tx)
            if row is None:
                last = tx.fetch_one("SELECT outcome FROM release_offers WHERE id = ? AND user_id = ?", (row_id, self.user_id))
                return HELD if last is not None and last["outcome"] in (None, "held") else GONE
            if row_id is not None and row["id"] != row_id:
                return GONE
            if row["started_at"] is not None:
                return OPENING
            if now >= parse_iso(row["ends_at"]):
                return GONE
            if busy:
                return NOT_NOW
            tx.execute("UPDATE release_offers SET started_at = ? WHERE id = ?", (_iso(now), row["id"]))
            return OPENING

        said = apply_transition(self._core, write=write)
        decision("release", "The wearer asked to start their release.", answer=said)
        return said

    def in_words(self, before: Callable[[str, str, datetime], object] | None):
        """The release question answered while an offer waits, and "start my release" in their own words; everything else goes to `before`."""
        from system.release_status import is_release_question

        def answer(user_id: str, text: str, now: datetime):
            if user_id == self.user_id and says_dont(text) and self.waiting(now):
                return OutgoingMessage(text=KEPT.format(until=self._until(self.current(), now)))
            if user_id == self.user_id and (says_start(text) or is_release_question(text)) and self.waiting(now):
                if not says_start(text):
                    return OutgoingMessage(text=f"Your release is ready and waits for you. Press **Start my release**, or write \"start my release\", any time until "
                                                f"**{self._until(self.current(), now)}**.")
                return OutgoingMessage(text=LATE if self._now() - now > _LATE else self._start(None, now))
            if user_id == self.user_id and asks_for_it(text) and self.waiting(now):
                return OutgoingMessage(text=YOURS.format(until=self._until(self.current(), now)))
            return before(user_id, text, now) if before is not None else None

        return answer
