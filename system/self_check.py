"""
system/self_check.py

D286 (owner, 2026-12-23: "Build the project so that it needs your intervention less", then "Yes" to a nightly self-check): once a day (from 04:00, or at
the first pass after the PC comes on) the bot looks through its own records for what until now somebody had to find and repair by hand:
- a missed check-in or an open question about a missed task that was its own doing after all (system/own_fault.py) no longer counts;
- a question about a task that did not fail is closed;
- a check-in or task left hanging long after its time is closed without consequence;
- a release that opened without the wearer starting it (D279 rules that out) gives its token back.
What it can't settle goes to the owner, once: a notice that never arrived, a question open for a week, an error that keeps coming back.
Every part is idempotent, so a second pass after a restart changes nothing.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso

logger = logging.getLogger("ai_coach_keyholder.self_check")

__all__ = ["SelfCheck", "ErrorTally", "FROM_HOUR"]

FROM_HOUR = 4
LOOK_BACK = timedelta(days=2)
HANGING = timedelta(hours=36)
OPEN_TOO_LONG = timedelta(days=7)
KEEPS_FAILING = 5
_NOT_OURS = ("discord", "httpx", "httpcore", "urllib3", "aiohttp", "asyncio")          # their lines can hold addresses; some of ours use the module name
_OPEN_FINDING = "('waiting', 'judging', 'decided', 'open', 'offered')"


class ErrorTally(logging.Handler):
    """Counts errors by the text in the code, never by what was filled in: no names, no words of anybody."""

    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.seen: Counter[str] = Counter()

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith(_NOT_OURS):
            self.seen[str(record.msg)[:200]] += 1

    def take(self) -> list[tuple[str, int]]:
        seen, self.seen = self.seen, Counter()
        return [(text, n) for text, n in seen.most_common() if n >= KEEPS_FAILING]


class SelfCheck:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime], own_fault, obedience=None,
                 tell_owner: Callable[[str, str], None] | None = None, errors: ErrorTally | None = None) -> None:
        """`tell_owner(key, text)`: one notice per key, ever."""
        self._core, self.user_id, self._local, self._fault, self._obedience = core, user_id, local, own_fault, obedience
        self._tell, self._errors = tell_owner, errors
        self._done: date | None = None

    def tick(self, now: datetime) -> dict[str, int] | None:
        here = self._local(now)
        if here.hour < FROM_HOUR or self._done == here.date():
            return None
        self._done = here.date()
        return self.run(now)

    def run(self, now: datetime) -> dict[str, int]:
        found = {}
        for name, part in (("check_ins", self._check_ins), ("findings", self._findings), ("hanging_check_ins", self._hanging_check_ins),
                           ("hanging_tasks", self._hanging_tasks), ("releases", self._releases), ("told", self._decisions)):
            try:
                found[name] = part(now)
            except Exception:
                logger.exception("A part of the daily self-check failed (%s); the others go on.", name)
        decision("self_check", "The daily self-check ran.", **found)
        return found

    def _rows(self, sql: str, *args) -> list[dict]:
        with self._core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all(sql, args)]

    # ------------------------------------------------------------------ what it puts right

    def _check_ins(self, now: datetime) -> int:
        from supervision.checkins import DUTY_SLOTS, MORNING_SLOT, excuse_missed_check_in
        fixed = 0
        for r in self._rows("SELECT id, slot_index, sent_at, deadline_at FROM check_ins WHERE user_id = ? AND status = 'missed' AND sent_at IS NOT NULL "
                            "AND deadline_at >= ?", self.user_id, _iso(now - LOOK_BACK)):
            why = self._fault.check_in(parse_iso(r["sent_at"]), parse_iso(r["deadline_at"]), any_answer=r["slot_index"] in (MORNING_SLOT, *DUTY_SLOTS))
            if why is not None and excuse_missed_check_in(self._core, user_id=self.user_id, check_in_id=r["id"], reason=f"self-check: {why}", now=now):
                fixed += 1
        return fixed

    def _findings(self, now: datetime) -> int:
        from infractions.signals import SignalKind, withdraw_finding
        fixed = 0
        for r in self._rows(f"SELECT s.id AS signal_id, o.* FROM infraction_signals s JOIN obedience_tasks o ON o.id = s.subject_id WHERE s.user_id = ? "
                            f"AND s.kind = ? AND s.status IN {_OPEN_FINDING}", self.user_id, SignalKind.OBEDIENCE_MISSED.value):
            decided = parse_iso(r["decided_at"]) if r["decided_at"] else now
            if r["status"] in ("passed", "cancelled", "skipped") or self._fault.task(r, r["outcome"] or "", decided) is not None:
                fixed += withdraw_finding(self._core, r["signal_id"], reason="I checked my records again.", now=now, cleared_reason="own_fault")
        return fixed

    def _hanging_check_ins(self, now: datetime) -> int:
        from infrastructure.database import apply_transition
        return apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "UPDATE check_ins SET status = 'skipped', updated_at = ? WHERE user_id = ? AND ((status = 'sent' AND deadline_at < ?) OR (status = 'scheduled' AND due_at < ?))",
            (_iso(now), self.user_id, _iso(now - HANGING), _iso(now - HANGING))).rowcount)

    def _hanging_tasks(self, now: datetime) -> int:
        if self._obedience is None:
            return 0
        return sum(self._obedience.drop_hanging(r["id"], now) for r in self._rows(
            "SELECT id FROM obedience_tasks WHERE user_id = ? AND status IN ('planned', 'asking', 'assigned') AND COALESCE(deadline, planned_at) < ? AND local_date < ?",
            self.user_id, _iso(now - HANGING), self._local(now - HANGING).date().isoformat()))

    def _releases(self, now: datetime) -> int:
        from release_engine.service import refund_release
        fixed = 0
        for r in self._rows("SELECT authorization_decision_id AS id, created_at FROM token_ledger WHERE user_id = ? AND entry_type = 'spend' "
                            "AND reason_code = 'single_barrier_release' AND created_at >= ? AND created_at >= (SELECT MIN(offered_at) FROM release_offers WHERE user_id = ?)",
                            self.user_id, _iso(now - LOOK_BACK), self.user_id):
            at = parse_iso(r["created_at"])
            if not self._rows("SELECT 1 FROM release_offers WHERE user_id = ? AND started_at IS NOT NULL AND started_at <= ? AND started_at >= ?",
                              self.user_id, _iso(at + timedelta(minutes=5)), _iso(at - timedelta(hours=2))):
                fixed += refund_release(self._core, release_id=r["id"], reason="self-check: it opened without the wearer starting it", now=now) is not None
        return fixed

    # ------------------------------------------------------------------ what it can only report

    def _decisions(self, now: datetime) -> int:
        if self._tell is None:
            return 0
        told = [(f"undelivered:{r['id']}", f"A message of kind \"{r['kind']}\" from {self._local(parse_iso(r['created_at'])).strftime('%d %b').lstrip('0')} could not be "
                                           "delivered, and I stopped trying. Please check that I can still write there.")
                for r in self._rows("SELECT id, kind, created_at FROM notifications WHERE user_id = ? AND status = 'failed' AND created_at >= ?", self.user_id, _iso(now - LOOK_BACK))]
        told += [(f"open:{r['id']}", "A question about a possible rule break has been open for a week and I can't settle it. Ask Claude to look at it.")
                 for r in self._rows(f"SELECT id FROM infraction_signals WHERE user_id = ? AND status IN {_OPEN_FINDING} AND created_at < ?", self.user_id, _iso(now - OPEN_TOO_LONG))]
        if self._errors is not None:
            told += [(f"error:{self._local(now).strftime('%G-%V')}:{text}", f"Something in me keeps failing ({n} times since my last check): \"{text}\" Ask Claude to look at it.")
                     for text, n in self._errors.take()]
        for key, text in told:
            self._tell(f"self_check:{key}", text)
        return len(told)
