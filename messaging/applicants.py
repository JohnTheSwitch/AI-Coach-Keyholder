"""
messaging/applicants.py

D287 (owner, 2026-12-23: "Can you look into people's profile on statistics, so we could automatise more who will be allowed and who not?", then "yes,
build it"): somebody new writes to the keyholder account, and their public Chaster profile is read once.
- good: enough experience (LONGEST, TOTAL, LOCKS, MONTHS). The owner's own saved message goes to them by itself, when they write about testing;
- unsure: less than that, hidden or unreadable statistics. The owner gets the numbers and decides;
- no: a suspended or disabled account, or a stated age under 18. Nothing is sent, and there is nothing to approve.
Only the owner's Approve ever invites anybody. At PLACES testers the message is not sent any more.

Emergency unlocks are never counted or shown: wearers are told that way out is always theirs. The numbers stand only in the notice to the owner.
The message is a file outside the repository (data/tester_message.txt); without it nothing is sent.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from infrastructure.decision_log import decision

logger = logging.getLogger("ai_coach_keyholder.messaging.applicants")

__all__ = ["Applicants", "Fit", "judge", "asks_to_join", "saved_message", "PLACES"]

DAY = 86400
LONGEST, TOTAL, LOCKS, MONTHS, PLACES = 14 * DAY, 60 * DAY, 10, 6, 5
# Owner, 2026-12-23: only somebody who writes about testing ("helping to test, wanting to be a tester...") counts as a good fit
_ASKS = re.compile(r"\b(?:beta[- ]?)?test(?:s|er|ers|ing)?\b", re.IGNORECASE)
_ELSE = re.compile(r"\b(?:releas\w*|unlock\w*|emergency|help me|need (?:some |your )?help|please help|mistake|accident\w*|by error|stop|let me out|report\w*|scam\w*|"
                   r"not interested|(?:don't|do not|not|no longer|never) (?:want\w* |going |here |looking |interested |like )?(?:to |in |for )?(?:be |become )?(?:a |your )?test\w*|"
                   r"test (?:locks?|message)|(?:just|is|was|only) a test(?!er))\b", re.IGNORECASE)
_MINOR = re.compile(r"\b(?:i'?m|i am|im|age[d:]?|only)\s*(?:1[0-7])\b(?!\s*(?:days?|weeks?|months?|years? (?:in|of|locked)|%|cm|h\b|hours?))", re.IGNORECASE)


@dataclass(frozen=True)
class Fit:
    kind: str                       # good | unsure | no
    words: str


def _num(source: object, key: str) -> float | None:
    value = source.get(key) if isinstance(source, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _months(joined: object, now: datetime) -> int | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})", joined) if isinstance(joined, str) else None
    return None if match is None else (now.year - int(match[1])) * 12 + now.month - int(match[2])


def _days(seconds: float) -> str:
    days = seconds / DAY
    return f"{days:.0f} days" if days >= 10 else f"{days:.1f} days"


def asks_to_join(text: str) -> bool:
    plain = (text or "").replace("\u2019", "'")
    return _ASKS.search(plain) is not None and _ELSE.search(plain) is None


def judge(profile: tuple[dict, dict | None] | None, text: str, now: datetime) -> Fit:
    """`profile`: (overview, statistics or None) as Chaster returns them; None: could not be read."""
    if _MINOR.search((text or "").replace("\u2019", "'")) is not None:
        return Fit("no", "They seem to say they're under 18.")
    if profile is None:
        return Fit("unsure", "I couldn't read their profile.")
    overview, statistics = profile
    user, head = overview.get("user") if isinstance(overview.get("user"), dict) else {}, overview.get("headline")
    if user.get("isSuspendedOrDisabled") is True or user.get("isSuspended") is True or user.get("isDisabled") is True:
        return Fit("no", "Their account is suspended or disabled.")
    age = _num(user, "age")
    if age is not None and age < 18:
        return Fit("no", "Their profile gives an age under 18.")
    longest, total, locks, months = _num(head, "longestLockSeconds"), _num(head, "timeLockedSeconds"), _num(head, "locksCompleted"), _months(user.get("joinedAt"), now)
    if overview.get("showPublicStatistics") is False or None in (longest, total, locks):
        return Fit("unsure", "Their statistics are hidden.")
    said = [f"longest lock {_days(longest)}", f"{_days(total)} locked in total", f"{locks:.0f} locks finished"]
    if months is not None:
        said.append(f"on Chaster for {months} months" if months < 24 else f"on Chaster for {months // 12} years")
    activity = (statistics.get("wearer") or {}).get("activity") if isinstance(statistics, dict) and isinstance(statistics.get("wearer"), dict) else None
    if (average := _num(activity, "averageLockDuration")) is not None:
        said.append(f"lately {_days(average)} per lock")
    if deserted := _num(activity, "desertedLocks"):
        said.append(f"{deserted:.0f} abandoned lately")
    numbers = "Their numbers: " + ", ".join(said) + "."
    short = [what for what, bad in (("the longest lock", longest < LONGEST), ("the total time", total < TOTAL), ("the number of locks", locks < LOCKS),
                                    ("the time on Chaster", months is None or months < MONTHS)) if bad]
    return Fit("unsure", f"{numbers} Below your limits: {', '.join(short)}.") if short else Fit("good", f"{numbers} Their numbers fit your limits.")


def saved_message(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


class Applicants:
    def __init__(self, *, profile: Callable[[str, datetime], tuple[dict, dict | None]], places_taken: Callable[[], int], known: Callable[[str], bool],
                 message: Callable[[], str | None], only_theirs: Callable[[str, str, datetime], bool], send: Callable[[str, str], bool]) -> None:
        """`known(account)`: was a wearer or invited before; `only_theirs(conversation_id, account, now)`: nobody has answered in that conversation yet."""
        self._profile, self._taken, self._known, self._message, self._only_theirs, self._send = profile, places_taken, known, message, only_theirs, send

    def look(self, username: str, text: str, now: datetime) -> Fit:
        try:
            profile = self._profile(username, now)
        except Exception as exc:
            logger.warning("A profile could not be read (%s, status %s).", type(exc).__name__, getattr(exc, "status_code", None))
            profile = None
        return judge(profile, text, now)

    def answer(self, fit: Fit, *, account: str, conversation_id: str, text: str, now: datetime) -> str:
        """Sends the saved message to a good fit's first message, and says to the owner what was done."""
        if fit.kind != "good":
            return "Nothing was sent to them."
        try:
            if self._taken() >= PLACES:
                return f"You have {PLACES} testers already, so I sent nothing."
            if not asks_to_join(text):
                return "They didn't write about testing, so I don't count them as a good fit, and I sent nothing."
            if self._known(account) or not self._only_theirs(conversation_id, account, now):
                return "You've been in touch before, so I sent nothing."
            message = self._message()
            if message is None:
                return "Your saved message is missing, so I sent nothing."
            sent = self._send(conversation_id, message)
        except Exception as exc:
            logger.warning("The saved message could not be sent to somebody new (%s, status %s).", type(exc).__name__, getattr(exc, "status_code", None))
            sent = False
        decision("join", "The owner's saved message was sent to somebody new." if sent else "The owner's saved message could not be sent.")
        return "I sent them your saved message; their answer comes to you." if sent else "I tried to send your saved message, but it failed. Please check their chat."
