"""
system/fact_check.py

D285 (live, 2026-12-23): a wearer asked about the task and the lines the bot had given the evening before; the model answered "No tasks were
assigned yesterday", and to the correction "I don't recall assigning any tasks". The records are in its prompt now (D284); this is the check
after it: a reply that denies what the records show never goes out, the records answer instead. One that did get out (an older version, a
failed read) is put right by the bot itself, once, the same day. Patterns and records only, no model.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from notifications.queue import enqueue_in_transaction

logger = logging.getLogger("ai_coach_keyholder.fact_check")

__all__ = ["FactCheck", "denies_open_task", "denies_giving"]

_OPEN = ("still open", "offered", "in Chaster")
_THING = r"(?:tasks?|lines?|workouts?)"
_DENIES_GIVING = re.compile(
    rf"\bno (?:\w+ )?{_THING} (?:was|were|has been|have been) (?:assigned|given|set|asked)"
    rf"|\b(?:don'?t|do not|can'?t|cannot) (?:recall|remember) (?:assigning|giving|asking|setting|any)\b[^.!?]{{0,40}}\b{_THING}"
    rf"|\bi (?:didn'?t|did not|haven'?t|have not|never) (?:assign|give|gave|set|ask|given|assigned|asked)\w*\b[^.!?]{{0,30}}\b{_THING}"
    rf"|\bi (?:don'?t|do not|never) (?:give|assign|set|hand out) (?:you )?(?:any )?tasks?\b(?! (?:that|when|while|if|on|during|without|like|until|before|after|in|at)\b)"          # D294: "I don't give tasks, darling", on a day with a task
    rf"|\bthere (?:was|were) no {_THING}\b", re.IGNORECASE)
_DENIES_OPEN = re.compile(r"\byou (?:don'?t|do not) have (?:a|any) (?:open )?tasks?\b|\byou have no (?:open )?tasks?\b|\bno (?:open )?tasks? (?:right now|today|for you|at the moment|yet)\b|"
                          r"\bthere(?:'s| is| are) no (?:open )?tasks?\b", re.IGNORECASE)


def _plain(text: str) -> str:
    return (text or "").replace("\u2019", "'")


def denies_open_task(text: str) -> bool:
    return _DENIES_OPEN.search(_plain(text)) is not None


def denies_giving(text: str) -> bool:
    return _DENIES_GIVING.search(_plain(text)) is not None


def _named(task: dict) -> bool:
    return not task["task"].startswith(("not chosen", "none:", "chosen when"))


def _what(task: dict) -> str:
    return re.split(r"\s*\bPhoto:", task["task"], maxsplit=1)[0]          # what to do, not how to show it


def _became(state: str) -> str:
    if state.startswith("cancelled"):
        return "I took it back, so nothing is owed for it"
    if state.startswith("skipped"):
        return "it came off, and that costs nothing"
    if state.startswith(("verified", "done")):
        return "you did it"
    if state.startswith("failed"):
        return "it wasn't done in time"
    return state.split(":")[0]


class FactCheck:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime], tasks: Callable[[str, datetime], list[dict]],
                 lines: Callable[[str], dict | None]) -> None:
        """`tasks(user_id, at)`: the tasks of that day (obedience.get_obedience_today); `lines(user_id)`: lines.service.get_lines_owed."""
        self._core, self.user_id, self._local, self._tasks, self._lines = core, user_id, local, tasks, lines
        self._seen: datetime | None = None

    def check(self, reply: str, at: datetime) -> str | None:
        """The records' answer when the reply denies what they show, else None. Never raises."""
        try:
            return self._answer(reply, at)
        except Exception:
            logger.exception("A reply could not be checked against the records; it goes out as it is.")
            return None

    def _answer(self, reply: str, at: datetime) -> str | None:
        giving, open_now = denies_giving(reply), denies_open_task(reply)
        if not giving and not open_now:
            return None
        today = [t for t in self._tasks(self.user_id, at) if _named(t)]
        still_open = [t for t in self._tasks(self.user_id, at) if t["state"].startswith(_OPEN)]
        if not giving:
            return self._say([], still_open, []) if still_open else None
        only_today = re.search(r"\btoday\b", reply, re.IGNORECASE) is not None
        before = [] if only_today else [t for t in self._tasks(self.user_id, at - timedelta(days=1)) if _named(t)]
        lines = self._lines(self.user_id) or {}
        since = (self._local(at) - timedelta(days=0 if only_today else 1)).date().isoformat()
        asked = [r for r in lines.get("release", ()) if r["asked"] >= since]
        if not before and not today and not asked and not (re.search(r"\blines?\b", reply, re.IGNORECASE) and lines.get("owed")):
            return None
        return self._say(before, today, asked, owed=int(lines.get("owed") or 0))

    @staticmethod
    def _say(before: list[dict], today: list[dict], asked: list[dict], *, owed: int = 0) -> str:
        said = [f"Yesterday I gave you this: \"{_what(t)}\" ({_became(t['state'])})." for t in before]
        said += [f"Today's: \"{_what(t)}\" ({_became(t['state'])})." if _named(t) else f"Today's task is {t['state']}." for t in today]
        for r in asked:
            said.append(f"I also asked for {r['lines']} lines before a release" + (", and you don't have to write them any more." if r["taken_back"] else "; they're not written yet."))
        if owed:
            said.append(f"You owe {owed} lines.")
        elif before and not today and all(r["taken_back"] for r in asked):
            said.append("Nothing of that is still to do.")
        return " ".join(said)

    # ------------------------------------------------------------------ one that got out

    def correct_sent(self, now: datetime) -> int:
        """A wrong denial already sent today is put right once, in the bot's own message."""
        since = self._seen or now - timedelta(hours=24)
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT id, created_at, content, from_model FROM conversation_messages WHERE role = 'assistant' AND created_at > ? ORDER BY created_at",
                                (_iso(since),))
        wrong = None
        for r in rows:
            at = parse_iso(r["created_at"])
            if r["from_model"] == 0 or self._local(at).date() != self._local(now).date():
                continue
            if denies_giving(r["content"] or "") and (right := self._answer(r["content"], at)) is not None:
                wrong = (r["id"], right)
        self._seen = parse_iso(rows[-1]["created_at"]) if rows else since
        if wrong is None:
            return 0

        def write(tx, _s) -> bool:
            return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"corrected:{wrong[0]}", now=now,
                                               text=f"I told you something wrong earlier today. {wrong[1]}"))

        if not apply_transition(self._core, write=write):
            return 0
        decision("fact_check", "A wrong denial was corrected by the bot itself.")
        return 1
