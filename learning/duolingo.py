"""
learning/duolingo.py

D148 (owner, 2026-12-08): "I said no studying tasks because I never studied for school, but that's why my grades in German classes started
falling down and therefore I decided to download Duolingo. I am currently on streak 8 and would be eager to incorporate it into the system."
His choices: +0.05 toward the next token a day, nothing lost on a day without it, a reminder at 20:00.

He sends a screenshot of his Duolingo streak in a DM. The local vision model only reads it (`read(image) -> raw JSON`, wired in system/);
this module decides in code what counts:

- only a Duolingo screen with the streak number, and not one whose streak flame shows today's lesson still undone;
- one day a day (his local date), and the streak must be new: higher than the last one counted, by at most the days since then (a streak
  freeze adds nothing, so less is fine), or a fresh start (1 or 2) after a gap. An old screenshot sent again shows an old number and fails.

Provider-reported: a screenshot is evidence, not proof. Only writer of `duolingo_days` (migration 117).
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time
from decimal import Decimal
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.pass_errors import log_pass_failure
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.learning")

__all__ = ["DuolingoStreak", "DUOLINGO_BONUS", "REMIND_AT", "READ_PROMPT", "READ_SCHEMA", "parse_reading", "get_duolingo_done"]

DUOLINGO_BONUS = Decimal("0.05")      # owner, 2026-12-08: "+0.05 a day"
REMIND_AT = time(20, 0)               # owner, 2026-12-08: "Yes, at 20:00"
REMIND_TEXT = ("No Duolingo yet today. Do your lesson and send me a screenshot of your streak: it's +0.05 toward your next token. "
               "Skipping it costs nothing.")

READ_PROMPT = (
    "This is a phone screenshot. Read it and answer with ONLY one JSON object.\n"
    "is_duolingo: true only if it is the Duolingo app showing the user's day streak (the flame with a number).\n"
    "streak: the day streak number shown next to or under the flame, or null.\n"
    "flame_lit: true if the streak flame is orange/coloured (today's lesson done), false if it is grey, null if you can't tell.\n"
    "Copy what is on the screen; never guess."
)
READ_SCHEMA = {
    "type": "object",
    "properties": {
        "is_duolingo": {"type": "boolean"},
        "streak": {"type": ["integer", "null"]},
        "flame_lit": {"type": ["boolean", "null"]},
    },
    "required": ["is_duolingo", "streak", "flame_lit"],
}


def parse_reading(raw: object) -> dict | None:
    try:
        data = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def get_duolingo_done(core: CoreDatabase, user_id: str, local_date: str) -> bool:
    """Read-only (D148, the daily evaluation): his streak screenshot counted for that local day."""
    with core.transaction() as tx:
        return tx.fetch_one("SELECT 1 FROM duolingo_days WHERE user_id = ? AND local_date = ?", (user_id, local_date)) is not None


class DuolingoStreak:
    def __init__(self, core: CoreDatabase, *, user_id: str, read: Callable[[bytes], str], today: Callable[[datetime], date],
                 local: Callable[[datetime], datetime], enabled: Callable[[], bool] = lambda: True) -> None:
        self._core, self.user_id, self._read, self._today, self._local = core, user_id, read, today, local
        self._enabled = enabled                   # D150: the wearer's `duolingo` switch (features/service.py)

    def _last(self, before: date) -> tuple[date, int] | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT local_date, streak FROM duolingo_days WHERE user_id = ? AND local_date < ? ORDER BY local_date DESC LIMIT 1",
                               (self.user_id, before.isoformat()))
        return None if row is None else (date.fromisoformat(row["local_date"]), int(row["streak"]))

    def handle(self, user_id: str, images: tuple[bytes, ...], now: datetime) -> str | None:
        """The reply to a DM with pictures, or None when none of them is a Duolingo streak (the message is then handled as usual)."""
        if user_id != self.user_id or not images or not self._enabled():
            return None
        today = self._today(now)
        for image in images[:2]:
            try:
                reading = parse_reading(self._read(image))
            except Exception:
                logger.exception("A Duolingo screenshot could not be read.")
                return "I couldn't read that picture right now. Try again in a few minutes."
            # D155: what the image model read, whatever is decided from it (his own app's numbers: never a Trust score).
            decision("learning", "A picture was read as a Duolingo streak." if reading and reading.get("is_duolingo") is True else "A picture was not read as a Duolingo streak.",
                     reading=None if reading is None else ", ".join(f"{k}: {v}" for k, v in reading.items()), local_date=today.isoformat())
            if not reading or reading.get("is_duolingo") is not True:
                continue
            streak = reading.get("streak")
            if isinstance(streak, bool) or not isinstance(streak, int) or not 1 <= streak <= 10000:
                return "I can see Duolingo, but I can't read your streak number. Send a screenshot where the flame and its number are clear."
            if reading.get("flame_lit") is False:
                return "Your streak flame is still grey: today's lesson isn't done yet. Do it, then send the screenshot again."
            if get_duolingo_done(self._core, self.user_id, today.isoformat()):
                return "I already have today's Duolingo. See you tomorrow."
            last = self._last(today)
            if last is not None:
                days = (today - last[0]).days
                grew = last[1] < streak <= last[1] + days
                restarted = days >= 2 and streak <= 2
                if not (grew or restarted):
                    decision("learning", "Duolingo screenshot with no new streak day: not counted.", streak=streak, last=last[1],
                             last_date=last[0].isoformat())
                    return (f"That shows a streak of {streak}, but the last one I counted was {last[1]} on "
                            f"{last[0].strftime('%d %b').lstrip('0')}. Send today's screenshot, after today's lesson.")

            def write(tx: Transaction, _s: object) -> bool:
                done = tx.execute("INSERT OR IGNORE INTO duolingo_days (user_id, local_date, streak, received_at) VALUES (?, ?, ?, ?)",
                                  (self.user_id, today.isoformat(), streak, _iso(now))).rowcount == 1
                if done:
                    from notifications.queue import withdraw_in_transaction
                    withdraw_in_transaction(tx, f"duolingo:remind:{today.isoformat()}")
                return done

            if not apply_transition(self._core, write=write):
                return "I already have today's Duolingo. See you tomorrow."
            decision("learning", "Duolingo streak day counted.", local_date=today.isoformat(), streak=streak)
            return (f"Got it: Duolingo streak {streak}. That's +{DUOLINGO_BONUS} toward your next token at midnight. Gut gemacht.")
        return None

    resting: Callable[[datetime], bool] | None = None          # D291: no reminder on a health break; a screenshot he sends still counts

    def remind_tick(self, now: datetime) -> bool:
        """Once a day from REMIND_AT local: one reminder, when today's screenshot hasn't come. Queued, so quiet hours hold it; a reminder
        still waiting when the screenshot arrives is taken back, and one from an earlier day is never sent."""
        today = self._today(now)
        on = self._enabled() and not (self.resting is not None and self.resting(now))

        def write(tx: Transaction, _s: object) -> bool:
            from notifications.queue import enqueue_in_transaction, withdraw_in_transaction
            for row in tx.fetch_all("SELECT dedupe_key FROM notifications WHERE kind = 'duolingo' AND user_id = ? AND status = 'pending' "
                                    "AND attempts = 0", (self.user_id,)):
                if row["dedupe_key"] != f"duolingo:remind:{today.isoformat()}" or not on:
                    withdraw_in_transaction(tx, row["dedupe_key"])
            if not on or self._local(now).time() < REMIND_AT:
                return False
            if tx.fetch_one("SELECT 1 FROM duolingo_days WHERE user_id = ? AND local_date = ?", (self.user_id, today.isoformat())):
                return False
            return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="duolingo", dedupe_key=f"duolingo:remind:{today.isoformat()}",
                                               text=REMIND_TEXT, now=now))

        queued = bool(apply_transition(self._core, write=write))
        if queued:
            decision("learning", "Reminded about today's Duolingo.", local_date=today.isoformat())
        return queued

    async def loop(self, clock, *, interval_seconds: float = 600.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.remind_tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The Duolingo reminder pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
