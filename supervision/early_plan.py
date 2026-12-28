"""
supervision/early_plan.py

D312 (owner, 2026-12-28): a plan told the evening before or overnight is the next morning's report. Live, a wearer wrote in the evening what the next
day would bring; the bot asked again in the morning, while they were at work, and counted the report as missed. Pure functions.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from infrastructure.text import typed

__all__ = ["plan_for"]

EVENING = time(17, 0)
NIGHT_ENDS = time(4, 0)            # until then "tomorrow" is the day that is about to begin

_TOMORROW = re.compile(r"\b(?:tomorrow|tomorow|tommorow|tommorrow|tmrw)\b")
_TODAY = re.compile(r"\b(?:today|this morning|this afternoon)\b")
_PLAN = re.compile(r"\b(?:i'll|i will|i'm|i am|i have|i've got|i got|i plan|i need|i work|i want to|we'll|we will|we're|we are|we have|it'll|it will|it's|"
                   r"my plan|the plan|plans?|planning|gonna|going to|working|off work|day off)\b")
_NOT = re.compile(r"\b(?:day after tomorrow|don't know|do not know|no idea|not sure|can't say|if i|will you|can i|could i|may i|(?:see|talk to|hear from) you|ask|sore|"
                  r"(?:tell|write|text|message|answer|send|let) you|yesterday)\b")


def plan_for(text: str, sent: datetime) -> date | None:
    """The day whose plan this message (sent at local time `sent`) tells, when that day's morning report can already be done; else None."""
    evening, night = sent.time() >= EVENING, sent.time() < NIGHT_ENDS
    if not evening and sent.time() >= time(12, 0):
        return None
    day_word = _TOMORROW if evening else re.compile(f"{_TOMORROW.pattern}|{_TODAY.pattern}") if night else _TODAY
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", typed(text or "").lower()):
        if (day_word.search(sentence) and _PLAN.search(sentence) and not _NOT.search(sentence) and not sentence.rstrip().endswith("?")
                and len(sentence.split()) >= 5):
            return sent.date() + timedelta(days=1) if evening else sent.date()
    return None
