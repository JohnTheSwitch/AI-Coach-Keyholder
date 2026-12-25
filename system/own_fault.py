"""
system/own_fault.py

D285 (owner, 2026-12-23: "Build the project so that it needs your intervention less", then "Yes" to this list): before a missed check-in or task
counts, the bot looks at whether it caused the miss itself. Until now every one of these was found in the logs and taken back by hand:
- it was off for at least half the time there was to answer (another wearer's only: the owner can switch the PC off himself);
- its replies failed while its question was open;
- it said there was no task while one was open;
- it was told the task was done and did not take it in (only where a task counts on their word, without a photo);
- they had said beforehand that they would be out or busy then;
- another wearer had asked to skip that day's workout.
Facts come from the records and fixed patterns, never from a model. Nothing found, or a failed read, changes nothing: the usual path goes on.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from system.fact_check import denies_open_task

logger = logging.getLogger("ai_coach_keyholder.own_fault")

__all__ = ["OwnFault", "busy_spans", "wire_own_fault"]

NOW_LASTS = timedelta(hours=3)                       # "I'm out right now" without an end
WITH_MORE = timedelta(hours=6)                       # D296: "...at the moment, later we open the presents"
_WHO = r"(?:i'?m|i am|i'?ll be|i will be|we'?re|we are|we'?ll be|we will be|(?:my |the |our )?(?:family|friends|group of us)(?: \w+)? (?:is|are|will be))"
_BUSY = re.compile(
    rf"\b{_WHO}(?: (?:still|currently|just|now|probably|likely|all|really|very|going|heading))* "
    r"(?:at (?:my |our |the )?(?:family|friends?|parents|grandparents|in-laws|mom|mum|dad|sister|brother)(?:'s?)?\b|out(?! of)|away|busy|in a meeting|at (?:work right now|a |an |the (?!moment|gym))|with (?:my |our )?(?:family|friends|parents|husband|wife|partner|boyfriend|girlfriend|kids))"
    r"|\b(?:go|going|goin|have|having|see|seeing|get to|be at)\b[^.!?]{0,30}?\b(?:concert|cinema|movie|theat(?:er|re)|party|wedding|market|church|caroling|"
    r"dinner with|lunch with|family (?:event|activity|dinner|visit)|dance class|cooking class|airport|dentist|doctor'?s|appointment)\b", re.IGNORECASE)
_NOT_BUSY = re.compile(r"\b(?:not|isn'?t|won'?t|never|might|may|maybe|no longer|cancell?ed|sold out|yesterday|last (?:night|week)|was|were|went|tomorrow|next|"
                       r"this week|weekend|if|when|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.IGNORECASE)
_AT = re.compile(r"\bat (\d{1,2})(?::(\d{2}))? ?(am|pm)?\b|\bat (one|two|three|four|five|six|seven|eight|nine|ten|eleven)\b", re.IGNORECASE)
_HOURS = {w: i for i, w in enumerate(("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven"), 1)}
_PARTS = ((re.compile(r"\bmorning\b", re.IGNORECASE), 6, 12), (re.compile(r"\bafternoon\b", re.IGNORECASE), 12, 18),
          (re.compile(r"\b(?:evening|tonight)\b", re.IGNORECASE), 17, 24))
_NOW = re.compile(r"\b(?:right now|now|at the moment|currently|still)\b", re.IGNORECASE)
_PROMISED = re.compile(r"\brelock\b.*\b(?:won'?t|will not|doesn'?t|does not) count against you\b", re.IGNORECASE | re.DOTALL)


def busy_spans(text: str, said_at: datetime) -> list[tuple[datetime, datetime]]:
    """When the message says its writer is or will be out or busy, on the day it was sent (`said_at` in their own time). Doubt gives nothing."""
    spans = []
    day = said_at.replace(hour=0, minute=0, second=0, microsecond=0)
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", (text or "").replace("\u2019", "'")):
        found = _BUSY.search(sentence)
        if found is None or _NOT_BUSY.search(sentence) is not None or sentence.rstrip().endswith("?"):
            continue
        at = _AT.search(sentence)
        part = next((p for p in _PARTS if p[0].search(sentence) is not None), None)
        if at is not None:
            hour = _HOURS[at[4].lower()] if at[4] else int(at[1])
            if hour > 23:
                continue
            if (at[3] or "").lower() == "pm" and hour < 12 or not at[3] and hour < 8:
                hour += 12
            start = day + timedelta(hours=hour, minutes=int(at[2] or 0) - 30)
            spans.append((start, start + timedelta(hours=3, minutes=30)))
        elif part is not None:
            spans.append((max(day + timedelta(hours=part[1]), said_at), day + timedelta(hours=part[2])))
        elif _NOW.search(sentence) is not None or re.match(rf"{_WHO}\b", found[0], re.IGNORECASE):
            more = re.search(r"\b(?:later|afterwards|after that|and then)\b", sentence[found.end():], re.IGNORECASE) is not None
            spans.append((said_at, said_at + (WITH_MORE if more else NOW_LASTS)))
        elif re.search(r"\btoday\b", sentence, re.IGNORECASE):
            spans.append((said_at, day + timedelta(days=1)))
    return [s for s in spans if s[1] > s[0]]


def _covered(spans, start: datetime, end: datetime) -> bool:
    """The spans (merged) take up at least half of [start, end]."""
    total, reached = timedelta(0), start
    for lo, hi in sorted(spans):
        lo, hi = max(lo, reached), min(hi, end)
        if hi > lo:
            total, reached = total + (hi - lo), hi
    return end > start and total * 2 >= end - start


TAKEN_LATE = timedelta(minutes=15)


class OwnFault:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime], off_counts: bool,
                 photos: Callable[[], bool] = lambda: True) -> None:
        self._core, self.user_id, self._local, self._off_counts, self._photos = core, user_id, local, off_counts, photos

    # ------------------------------------------------------------------ what is asked

    def check_in(self, start: datetime, end: datetime, *, any_answer: bool = False) -> str | None:
        """Why an unanswered check-in is not theirs to answer for. `any_answer` (the morning report): being busy later is no reason."""
        return self._first((lambda: self._was_off(start, end), None if any_answer else lambda: self._said_busy(start, end)), start)

    def task(self, row: dict, outcome: str, now: datetime) -> str | None:
        """Why a task that was not done ("unanswered": the alone question; "missed": no proof by the deadline) is not their miss."""
        start = parse_iso(row.get("asked_at") or row["planned_at"])
        end = min(now, parse_iso(row["deadline"])) if row.get("deadline") else self._day_end(row["local_date"], now)
        checks = [lambda: self._denied_it(start, end)]
        if outcome == "unanswered":
            checks += [lambda: self._was_off(start, end), lambda: self._replies_failed(start, end), lambda: self._said_busy(start, end)]
        if outcome == "missed":
            checks += [lambda: self._said_done(row, start, end), lambda: self._answered_late(row, start, end), lambda: self._asked_to_skip(row, start, end)]
        return self._first(checks, start) if outcome in ("unanswered", "missed") else None

    def late_relock(self, start: datetime, now: datetime) -> str | None:
        """A notice told them that relocking late would not count."""
        def told() -> str | None:
            with self._core.transaction() as tx:
                rows = tx.fetch_all("SELECT text FROM notifications WHERE user_id = ? AND status = 'delivered' AND delivered_at >= ? AND delivered_at <= ?",
                                    (self.user_id, _iso(start - timedelta(hours=1)), _iso(now)))       # told just before the end counts too
            return "told_it_would_not_count" if any(_PROMISED.search(r["text"] or "") for r in rows) else None
        return self._first((told,), start)

    def _first(self, checks, start: datetime) -> str | None:
        try:
            found = next((why for check in checks if check is not None and (why := check())), None)
        except Exception:
            logger.exception("Whether the bot caused a miss could not be read; the usual path goes on.")
            return None
        if found is not None:
            decision("own_fault", "The bot caused this itself: it doesn't count.", reason=found, since=_iso(start))
        return found

    # ------------------------------------------------------------------ the records

    def _day_end(self, local_date: str, now: datetime) -> datetime:
        here = self._local(now)
        day = date.fromisoformat(local_date) + timedelta(days=1)
        return min(now, datetime(day.year, day.month, day.day, tzinfo=here.tzinfo).astimezone(now.tzinfo))

    def _messages(self, role: str, start: datetime, end: datetime) -> list[tuple[datetime, str, object]]:
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT created_at, content, from_model FROM conversation_messages WHERE role = ? AND created_at >= ? AND created_at <= ? "
                                "ORDER BY created_at", (role, _iso(start), _iso(end)))
        return [(parse_iso(r["created_at"]), r["content"] or "", r["from_model"]) for r in rows]

    def _was_off(self, start: datetime, end: datetime) -> str | None:
        if not self._off_counts:
            return None
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT down_since, back_at FROM bot_downtime WHERE back_at > ? AND down_since < ?", (_iso(start), _iso(end)))
        return "the_bot_was_off" if _covered([(parse_iso(r["down_since"]), parse_iso(r["back_at"])) for r in rows], start, end) else None

    def _replies_failed(self, start: datetime, end: datetime) -> str | None:
        from conversation_engine.fallback import FallbackReason, render_fallback
        failed = render_fallback(FallbackReason.GENERATION_UNAVAILABLE).text
        return "its_replies_failed" if any(text.startswith(failed) for _at, text, _m in self._messages("assistant", start, end)) else None

    def _denied_it(self, start: datetime, end: datetime) -> str | None:
        said = self._messages("assistant", start, end)
        return "it_said_there_was_no_task" if any(denies_open_task(text) for _at, text, model in said if model != 0) else None

    def _said_done(self, row: dict, start: datetime, end: datetime) -> str | None:
        if self._photos():
            return None
        from system.wearer_requests import says_done
        workout = str(row.get("catalog_key") or "").startswith("training:")
        return "they_had_said_it_was_done" if any(says_done(text, workout=workout) for _at, text, _m in self._messages("user", start, end)) else None

    def _answered_late(self, row: dict, start: datetime, end: datetime) -> str | None:
        """D288: they said they were alone, and the bot took it only much later: the moment they had for the task was gone."""
        from obedience.service import alone_in_words
        with self._core.transaction() as tx:
            taken = tx.fetch_one("SELECT MIN(occurred_at) AS at FROM domain_events WHERE event_type = 'obedience.alone_answered' AND payload_json LIKE ?",
                                 (f"%{row.get('id')}%",))
        if row.get("asked_at") is None or taken is None or taken["at"] is None:
            return None
        before = min(end, parse_iso(taken["at"]) - TAKEN_LATE)
        return ("their_answer_was_taken_late" if before > start and any(alone_in_words(text) == "alone" for _at, text, _m in self._messages("user", start, before))
                else None)

    def _asked_to_skip(self, row: dict, start: datetime, end: datetime) -> str | None:
        """Live, 2026-12-25: the request was misread and the workout stayed open. Only for another wearer: plans never cost them."""
        if not self._off_counts or not str(row.get("catalog_key") or "").startswith("training:"):
            return None
        from system.wearer_requests import says_no_time
        return "they_had_asked_to_skip_it" if any(says_no_time(text) for _at, text, _m in self._messages("user", start, end)) else None

    def _said_busy(self, start: datetime, end: datetime) -> str | None:
        day = self._local(start).replace(hour=0, minute=0, second=0, microsecond=0)
        spans = [span for at, text, _m in self._messages("user", day, end) for span in busy_spans(text, self._local(at))]
        return "they_had_said_they_were_busy" if _covered(spans, start, end) else None


def wire_own_fault(core: CoreDatabase, *, user_id: str, local, off_counts: bool, check_ins=None, obedience=None, signals=None) -> OwnFault:
    fault = OwnFault(core, user_id=user_id, local=local, off_counts=off_counts,
                     photos=(lambda ob=obedience: ob.photos()) if obedience is not None else (lambda: True))
    if check_ins is not None:
        check_ins.own_fault = fault.check_in
    if obedience is not None:
        obedience.own_fault = fault.task
    if signals is not None:
        signals.told_late_is_fine = fault.late_relock
    return fault
