"""
evening_summary/service.py

The evening summary (owner, 2026-12-20, idea 15, step 2 of the approved order: "Evening summary at 21:00. One message with the day's result,
what's still open (lines, task, training, relock) and tomorrow's plan. Anything with a deadline still comes on its own, on time.").

1. The question it answers: how did today go, what is still open, and what comes tomorrow?
2. State it owns: `evening_summaries` (migration 138): the days it was sent.
3. Interpretation: none. It reads the effects record, today's tasks, owed lines, an opening and tomorrow's training through their read APIs.
4. Read API: none needed yet.
5. Events: `evening_summary.sent`.
6. It never decides or changes anything, and never holds back something with a deadline or a button: only the routine notices in FOLDED
   (no buttons, not immediate) wait for it. Trust only as a direction; never the release hour.
7. No timeout-bearing state: a day without a row is sent at the next pass after AT, until the day ends.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, time, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback, log_pass_failure
from infrastructure.time_format import iso as _iso
from notifications.queue import enqueue_in_transaction, take_folded_in_transaction

__all__ = ["EveningSummary", "AT", "FOLDED", "FOLD_DELAY", "fold_until"]

logger = logging.getLogger(__name__)

AT = time(21, 0)                     # owner's idea 15: "Evening summary at 21:00"
FOLD_DELAY = timedelta(minutes=5)    # what waits for the summary is due a little after it, so the summary takes it in first
# Routine notices with no deadline and no button (30 days to 19 Dec: about 40 of them), and a Trust area rising for a reason.
FOLDED = frozenset({"penalty_window", "supervision", "extension_guard", "release_token_forecast", "penalty_warning", "token_earned_back",
                    "milestone"})
SMALL_EFFECTS = frozenset({"effects_small"})
_DAYS = "Mon Tue Wed Thu Fri Sat Sun".split()
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_SESSIONS = {"legs_a": "Legs A", "legs_b": "Legs B", "upper": "upper body", "upper_short": "short upper body", "legs_short": "short legs"}


def fold_until(zone, *, user_id: str):
    """The deferral rule for notifications.queue.set_deferral: this user's FOLDED (and small effect) notices made before AT wait until just
    after it; later ones go at once."""
    def defer(uid: str, kind: str, now: datetime) -> datetime | None:
        if uid != user_id or (kind not in FOLDED and kind not in SMALL_EFFECTS):
            return None
        local = now.astimezone(zone)
        if local.time() >= AT:
            return None
        return datetime.combine(local.date(), AT, tzinfo=zone) + FOLD_DELAY
    return defer


def _day_name(d: date) -> str:
    return f"{_DAYS[d.weekday()]} {d.day} {_MONTHS[d.month - 1]}"


class EveningSummary:
    def __init__(self, core: CoreDatabase, *, user_id: str, zone, effects, lines_owed, today_tasks, opening, planned, clock_text, ratchet=None) -> None:
        """Ports (read-only): `effects(start, end) -> [{cause_text, effect_text, cause_key}]`; `lines_owed() -> dict | None`;
        `today_tasks(local_date) -> [dict]` (obedience.get_obedience_today); `opening(now) -> dict | None`; `planned(local_date) -> str | None`
        (the training session key); `clock_text(dt) -> "HH:MM"`."""
        self._core = core
        self.user_id = user_id
        self._zone = zone
        self._effects, self._lines, self._tasks, self._opening, self._planned, self._clock = effects, lines_owed, today_tasks, opening, planned, clock_text
        self.token_waits_for = None                # D273: `(now) -> str | None`, the workouts the next token still needs
        self._ratchet = ratchet                    # D254: `(now) -> str | None`, what this week can do to the ratchet

    def _read(self, name: str, call, default):
        try:
            return call()
        except Exception:
            log_fallback(logger, "The evening summary could not read %s; that part is left out.", name)
            return default

    def compose(self, now: datetime) -> str:
        """Everything but the gathered notices; reads other modules (their own transactions), so it runs before the summary's write."""
        local = now.astimezone(self._zone)
        today = local.date()
        start = datetime.combine(today, time(0, 0), tzinfo=self._zone)
        parts = [f"**{_day_name(today)}**"]

        effects = self._read("the effects", lambda: self._effects(start, now), [])
        by_cause: dict[str, list[str]] = {}
        for e in effects:
            by_cause.setdefault(e.get("cause_text") or "Today", []).append(e["effect_text"])
        if by_cause:
            parts.append("**What it led to**\n" + "\n".join(f"\u2022 {c} \u2192 " + " \u00b7 ".join(dict.fromkeys(v)) for c, v in by_cause.items()))
        else:
            parts.append("**What it led to**\n\u2022 nothing changed today")

        open_items = []
        for t in self._read("today's tasks", lambda: self._tasks(today.isoformat()), []):
            if t.get("asking"):
                open_items.append("today's task: answer \"Are you alone right now?\" before midnight, or it counts as missed")
            elif t.get("due"):
                open_items.append(f"{str(t['task']).strip().rstrip('.:')} (due {t['due']})")
        owed = self._read("owed lines", self._lines, None) or {}
        if owed.get("owed"):
            sets = len(owed.get("sets") or [])
            open_items.append(f"{owed['owed']} lines owed ({sets} {'set' if sets == 1 else 'sets'})")
        needs = self._read("what the next token needs", lambda: self.token_waits_for(now), None) if self.token_waits_for is not None else None
        if needs:
            open_items.append(f"your next token needs {needs}")
        opening = self._read("an opening", lambda: self._opening(now), None)
        if opening:
            open_items.append("your cage is off and its time is over: relock now" if opening.get("overdue") else
                              f"your cage is off until {opening['until']}: relock on time")
        parts.append("**Still open**\n" + ("\n".join(f"\u2022 {i}" for i in open_items) if open_items else "\u2022 nothing"))

        line = self._read("the ratchet", lambda: self._ratchet(now), None) if self._ratchet is not None else None
        if line:
            parts.append(f"**This week**\n\u2022 {line}")
        tomorrow = today + timedelta(days=1)
        session = self._read("tomorrow's training", lambda: self._planned(tomorrow.isoformat()), None)
        if session:
            name = _SESSIONS.get(session, session.replace("_", " "))
            parts.append(f"**Tomorrow**\n\u2022 training: {name}" + (" (optional)" if "short" in session else ""))
        return "\n\n".join(parts)

    @staticmethod
    def _with_folded(text: str, folded: list[str]) -> str:
        return text + ("\n\n**Also today**\n" + "\n".join(f"\u2022 {t}" for t in folded) if folded else "")

    def tick(self, now: datetime) -> bool:
        local = now.astimezone(self._zone)
        if local.time() < AT:
            return False
        day = local.date().isoformat()
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM evening_summaries WHERE user_id = ? AND local_date = ?", (self.user_id, day)) is not None:
                return False
        base = self.compose(now)

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM evening_summaries WHERE user_id = ? AND local_date = ?", (self.user_id, day)) is not None:
                return False
            folded = take_folded_in_transaction(tx, user_id=self.user_id, kinds=FOLDED, now=now)
            take_folded_in_transaction(tx, user_id=self.user_id, kinds=SMALL_EFFECTS, now=now)     # the record already lists them
            tx.execute("INSERT INTO evening_summaries (user_id, local_date, sent_at, folded) VALUES (?, ?, ?, ?)",
                       (self.user_id, day, _iso(now), len(folded)))
            if not enqueue_in_transaction(tx, user_id=self.user_id, kind="evening_summary", dedupe_key=f"evening_summary:{day}",
                                          text=self._with_folded(base, folded), now=now, immediate=True):
                return False                                          # D310: unlocked, he is left alone; the day stays marked
            write_event(tx, DomainEvent(event_type="evening_summary.sent", source_module="evening_summary", occurred_at=now,
                                        payload={"user_id": self.user_id, "local_date": day, "folded": len(folded)}))
            return True

        sent = apply_transition(self._core, write=write)
        if sent:
            decision("evening_summary", "The evening summary was sent.", day=day)
        return sent

    async def loop(self, *, now, interval_seconds: float = 60.0) -> None:
        while True:
            try:
                self.tick(now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The evening-summary pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
