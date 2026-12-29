"""
supervision/day_out.py

D315 (owner, 2026-12-29, yes to "if someone says beforehand that they'll be out, check-ins wait until they're back and none count as missed").
Live, a wearer had written that they would be out all day; the evening check-in still ran out while they had no way to answer it.

`out_on` and `says_home` are pure readers. `DaysOut` owns the table `days_out` (migration 153). Additional wearers only (supervision/checkins.py asks it).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.text import typed
from infrastructure.time_format import iso as _iso
from supervision.early_plan import NIGHT_ENDS

__all__ = ["DaysOut", "out_on", "says_home"]

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_TOMORROW = re.compile(r"\b(?:tomorrow|tomorow|tommorow|tommorrow|tmrw)\b")
_TODAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening)|all day)\b")
_WEEKDAY = re.compile(rf"\b({'|'.join(_DAYS)})\b")
_WE = r"(?:i'll|i will|i'm|i am|i'm going to|gonna|going to|we'll|we will|we're|we are)"
_OUT = re.compile(
    rf"\b{_WE}(?: \w+){{0,2}} (?:out|away|travelling|traveling|on the road|on a trip)\b(?! of (?!the house\b|the office\b|town\b|home\b|the city\b|the country\b)| from (?:my|the) )"
    r"|\b(?:before|until|till|by the time) (?:i'm |i am |i |we're |we )?(?:(?:finally )?(?:com(?:e|ing)|get(?:ting)?|go(?:ing)?|head(?:ing)?|return(?:ing)?|be|am|are) )?(?:back )?home\b"
    r"|\b(?:home|back) (?:\w+ )?late\b"
    r"|\b(?:won't|will not|not) be (?:at |back )?home\b|\bnot (?:at )?home\b"
    r"|\bout of (?:the house|town|the city|the country)\b|\b(?:day|road) trip\b"
    r"|\b(?:won't|will not|don't) have (?:any |much )?(?:access to )?(?:my |a |the )?(?:phone|computer|laptop|internet|signal|service|reception|wifi)\b"
    r"|\b(?:no|without) (?:access to )?(?:my |a |the |any )?(?:phone|computer|laptop|internet|signal|reception|wifi)\b")
# D324: being on the way to company says it without "out" ("then I'm off to a dinner with friends"). A bare meal needs somebody or somewhere: "I'll go to lunch" is a break.
_MEAL = r"(?:supper|dinner|lunch|brunch|breakfast)"
_EVENT = r"(?:party|wedding|concert|cinema|movies|theatre|theater|restaurant|barbecue|bbq|funeral|birthday|festival)"
_VISIT = re.compile(
    rf"\b{_WE}\b.*\b(?:go|going|get|getting|head|heading|off|drive|driving|invited)(?: over| out| off)? (?:to|for) "
    rf"(?:(?:a|an|the|my|our|some)(?: \w+(?:'s)?)? (?:{_MEAL}|{_EVENT})|{_MEAL} (?:with|at) (?!home\b)|{_EVENT})\b")
_NOT = re.compile(r"\b(?:was|were|wasn't|yesterday|last (?:night|week)|if|wish|maybe|might|could|should|can i|may i|not going|not (?:out|away)|never|work(?:ing)? out|"
                  r"day after tomorrow|i'm back|i am back|got back|came back|just back)\b")
_HOME = re.compile(r"\b(?:i'm|i am|we're|we are|i(?:'ve)? (?:just |finally )?got|just got|finally|just) (?:finally |just |now )?(?:back|home)\b|^(?:back|home)(?: now| again)?\b"
                   r"|\b(?:got|came|come) (?:back )?home\b")
_NOT_HOME = re.compile(r"\b(?:when|until|till|before|once|after|if|not|back to|late|later|tomorrow|soon|by \d|at \d|around \d)\b|\b(?:home|back) (?:alone )?(?:all day|today)\b")


def _sentences(text: str) -> list[str]:
    return [s for part in re.split(r"(?<=[.!?])\s+|\n+", typed(text or "").lower()) if (s := part.strip())]


def out_on(text: str, sent: datetime) -> date | None:
    """The day this message (sent at local time `sent`) says they will be out; None for any other message."""
    first = sent.date() - timedelta(days=1) if sent.time() < NIGHT_ENDS else sent.date()       # at one at night "tomorrow" is the day about to begin
    for said in _sentences(text):
        if len(said) > 600 or said.endswith("?") or _NOT.search(said) is not None:
            continue
        visit = _VISIT.search(said) is not None
        if not visit and _OUT.search(said) is None:
            continue
        if _TOMORROW.search(said):
            return first + timedelta(days=1)
        if _TODAY.search(said):
            return sent.date()
        if (named := _WEEKDAY.search(said)) is not None:
            return first + timedelta(days=(_DAYS.index(named.group(1)) - first.weekday()) % 7)
        if visit:
            return sent.date()
    return None


def says_home(text: str) -> bool:
    """They are back ("I'm home", "Just got back")."""
    return any(_HOME.search(said) is not None and _NOT_HOME.search(said) is None and not said.endswith("?") for said in _sentences(text))


class DaysOut:
    def __init__(self, core: CoreDatabase, user_id: str) -> None:
        self._core, self._user = core, user_id

    def tell(self, day: date, now: datetime) -> bool:
        """They said it. True the first time."""
        return bool(apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "INSERT OR IGNORE INTO days_out (user_id, local_date, told_at) VALUES (?, ?, ?)", (self._user, day.isoformat(), _iso(now))).rowcount))

    def back(self, day: date, now: datetime) -> bool:
        return bool(apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "UPDATE days_out SET back_at = ? WHERE user_id = ? AND local_date = ? AND back_at IS NULL AND told_at < ?",
            (_iso(now), self._user, day.isoformat(), _iso(now))).rowcount))

    def is_out(self, day: date) -> bool:
        with self._core.transaction() as tx:
            return self._row(tx, day.isoformat(), "AND back_at IS NULL", ()) is not None

    def covers(self, local_date: str, asked_at: str) -> bool:
        """Something asked at `asked_at` came after they had said they would be out, and before they were back."""
        with self._core.transaction() as tx:
            return self._row(tx, local_date, "AND told_at <= ? AND (back_at IS NULL OR back_at > ?)", (asked_at, asked_at)) is not None

    def _row(self, tx: Transaction, day: str, more: str, args: tuple):
        return tx.fetch_one(f"SELECT 1 FROM days_out WHERE user_id = ? AND local_date = ? {more}", (self._user, day, *args))
