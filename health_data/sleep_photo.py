"""The morning Sleep Score screenshot (owner, 2026-12-03: "Yes" to "each morning the bot asks for your Sleep Score screenshot and reads it with
the image model you already have").

The night's score comes from a screenshot of Apple's Sleep Score page that he sends in a DM (the only source since D141 removed the export).
A local vision model reads it (`read(image) -> raw JSON`, wired in system/); this module decides what counts, in code:

- only Apple's Sleep Score page WITH its date (the page opened from the Sleep Score card, e.g. "Wed 3. 12."): the summary page has no date, and
  an old screenshot must not pass as today's;
- only the night that ended today (his local date): an earlier day was already counted at midnight;
- one score per night: a second screenshot for the same night changes nothing.

Provider-reported: a screenshot is evidence, not proof.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, time
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision

from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.health_data")

__all__ = ["READ_PROMPT", "READ_SCHEMA", "SleepPhoto", "parse_reading", "label_date", "duration_hours"]

READ_PROMPT = (
    "This is a phone screenshot. Read it and answer with ONLY one JSON object.\n"
    "is_sleep_score: true only if it shows Apple Health's \"Sleep Score\" with a number from 0 to 100.\n"
    "date_label: the date written at the top of the page exactly as shown (for example \"Wed 2. 12.\"), or null if no date is shown. "
    "The clock time in the status bar is not a date.\n"
    "score: the Sleep Score number, or null.\n"
    "duration: the sleep duration exactly as shown (for example \"6h 41m\" or \"6hr 44min\"), or null.\n"
    "Copy what is on the screen; never guess."
)
READ_SCHEMA = {
    "type": "object",
    "properties": {
        "is_sleep_score": {"type": "boolean"},
        "date_label": {"type": ["string", "null"]},
        "score": {"type": ["integer", "null"]},
        "duration": {"type": ["string", "null"]},
    },
    "required": ["is_sleep_score", "date_label", "score", "duration"],
}
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
ASK_TEXT = ("Good morning. Send me a screenshot of last night's Sleep Score: in the Health app, tap the Sleep Score card so the page shows "
            "today's date at the top. A score of 70 or more adds to your next token at midnight, if the day stays clean.")


def parse_reading(raw: object) -> dict | None:
    if not isinstance(raw, str):
        return None
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def label_date(label: object, today: date) -> date | None:
    """"Wed 2. 12." / "2. 12." / "2.12.2026" / "Dec 2" / "2 Dec" -> a date (this year, or last year for a December label read in January)."""
    if not isinstance(label, str):
        return None
    text = label.strip().lower()
    day = month = None
    numeric = re.search(r"\b(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?(?:\s*(\d{4}))?", text)
    if numeric:
        day, month = int(numeric.group(1)), int(numeric.group(2))
    else:
        named = re.search(r"\b([a-z]{3})[a-z]*\.?\s+(\d{1,2})\b", text) or re.search(r"\b(\d{1,2})\.?\s+([a-z]{3})[a-z]*", text)
        if named:
            a, b = named.group(1), named.group(2)
            name, number = (a, b) if not a.isdigit() else (b, a)
            month, day = _MONTHS.get(name[:3]), int(number)
    if not day or not month:
        return None
    year = today.year - 1 if month == 12 and today.month == 1 else today.year
    try:
        return date(year, month, day)
    except ValueError:
        return None


def duration_hours(text: object) -> float | None:
    """"6h 41m", "6hr 44min", "6 h 44 min" -> hours."""
    if not isinstance(text, str):
        return None
    match = re.search(r"(\d{1,2})\s*h(?:r|rs|ours?)?\s*(?:(\d{1,2})\s*m)?", text.lower())
    if match is None:
        return None
    hours = int(match.group(1)) + (int(match.group(2)) if match.group(2) else 0) / 60
    return round(hours, 2) if 0 < hours <= 24 else None


ASK_UNTIL = time(12, 0)    # live, 2026-12-08: asked at 05:27, the PC went off, and "Good morning ..." went out at 20:25: after noon the
                           # morning question is neither asked nor sent


class SleepPhoto:
    def __init__(self, core: CoreDatabase, health, *, read: Callable[[bytes], str], today: Callable[[datetime], date],
                 local: Callable[[datetime], datetime] | None = None, enabled: Callable[[], bool] = lambda: True) -> None:
        """`health`: health_data.service.HealthData (its user is the only one served). `local`: his wall clock (None: no ASK_UNTIL cut-off).
        `enabled`: the wearer's `sleep score` switch (D151, features/service.py): off, no question goes out and a screenshot is not read."""
        self._core = core
        self._enabled = enabled
        self._health = health
        self._read = read
        self._today = today
        self._local = local

    def _too_late(self, now: datetime) -> bool:
        return self._local is not None and self._local(now).time() >= ASK_UNTIL

    def withdraw_stale(self, now: datetime) -> int:
        """Takes back every morning question still waiting once it is no longer that morning (a later day, or past ASK_UNTIL)."""
        today = self._today(now)
        late = self._too_late(now) or not self._enabled()

        def write(tx: Transaction, _s: object) -> int:
            rows = tx.fetch_all("SELECT dedupe_key FROM notifications WHERE kind = 'sleep_photo' AND user_id = ? AND status = 'pending' "
                                "AND attempts = 0", (self.user_id,))
            stale = [r["dedupe_key"] for r in rows if late or r["dedupe_key"] != f"sleep_photo:ask:{today.isoformat()}"]
            from notifications.queue import withdraw_in_transaction
            return sum(1 for key in stale if withdraw_in_transaction(tx, key))

        taken = apply_transition(self._core, write=write)
        if taken:
            decision("health_data", "A morning Sleep Score question that never went out was taken back (no longer that morning).", count=taken)
        return int(taken or 0)

    @property
    def user_id(self) -> str:
        return self._health.user_id

    def handle(self, user_id: str, images: tuple[bytes, ...], now: datetime) -> str | None:
        """The reply to a DM with pictures, or None when none of them is a Sleep Score (the message is then handled as usual)."""
        if user_id != self.user_id or not images or not self._enabled():
            return None
        today = self._today(now)
        for image in images[:2]:
            try:
                reading = parse_reading(self._read(image))
            except Exception:
                logger.exception("A Sleep Score screenshot could not be read.")
                return "I couldn't read that picture right now. Try again in a few minutes."
            # D155: what the image model read, whatever is decided from it (his own app's numbers: never a Trust score).
            decision("health_data", "A picture was read as a Sleep Score." if reading and reading.get("is_sleep_score") is True else "A picture was not read as a Sleep Score.",
                     reading=None if reading is None else ", ".join(f"{k}: {v}" for k, v in reading.items()), local_date=today.isoformat())
            if not reading or reading.get("is_sleep_score") is not True:
                continue
            score = reading.get("score")
            if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 100:
                return "I can see a Sleep Score page, but I can't read the number. Send a sharper screenshot."
            shown = label_date(reading.get("date_label"), today)
            if shown is None:
                decision("health_data", "Sleep Score screenshot without a date: not counted.", score=score)
                return ("That screenshot has no date, so I can't tell which night it is. Tap the Sleep Score card so the page shows the date at "
                        "the top, and send that.")
            if shown != today:
                decision("health_data", "Sleep Score screenshot of another day: not counted.", shown=shown.isoformat(), today=today.isoformat())
                return (f"That's the Sleep Score of {shown.strftime('%d %b').lstrip('0')}. Only last night's counts, the page dated "
                        f"{today.strftime('%d %b').lstrip('0')}.")
            if self._health.get_apple_score(today) is not None:
                return "I already have last night's Sleep Score."
            self._health.record_apple_score(today, score, asleep_hours=duration_hours(reading.get("duration")), sleep_start=None, now=now,
                                         entered_by="read by the image model")
            decision("health_data", "Sleep Score read from his screenshot.", night_date=today.isoformat(), score=score)
            band = "High" if score >= 85 else "OK" if score >= 70 else "below OK"
            gain = {"High": "+0.08", "OK": "+0.04"}.get(band)
            return (f"Got it: last night's Sleep Score is {score} ({band}). "
                    + (f"That's {gain} toward your next token at midnight, if the day stays clean." if gain else
                       "That adds nothing tonight. Get to bed on time."))
        return None

    resting: Callable[[datetime], bool] | None = None          # D291: on a health break nothing is asked for; a screenshot he sends still counts

    def ask_tick(self, now: datetime) -> bool:
        """Once a day: the morning question, queued (not immediate) so quiet hours hold it until he is up; never after ASK_UNTIL."""
        self.withdraw_stale(now)
        if self._too_late(now) or not self._enabled() or (self.resting is not None and self.resting(now)):
            return False
        today = self._today(now)
        if self._health.get_apple_score(today) is not None:
            return False
        from notifications.queue import enqueue_in_transaction

        def write(tx: Transaction, _s: object) -> bool:
            return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="sleep_photo", dedupe_key=f"sleep_photo:ask:{today.isoformat()}",
                                               text=ASK_TEXT, now=now))

        queued = apply_transition(self._core, write=write)
        if queued:
            decision("health_data", "Asked for the morning Sleep Score screenshot.", night_date=today.isoformat())
        return bool(queued)

    async def loop(self, clock, *, interval_seconds: float = 600.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.ask_tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The Sleep Score question pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
