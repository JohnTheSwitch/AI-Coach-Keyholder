"""
ratchet/service.py

The strictness ratchet (owner, 2026-12-20, idea 12 in his own design: "add all of the steps above (decide the order) and each is added every
second week from sunday to monday. Then every clean week (not milestones) gets rid of one, so if the week that the ratchet would be added is
clean it would do nothing and if the week that wouldn't add a ratchet is clean it would get rid of one ratchet step"; "keep all of them" at a
release; clean week = option B; training as agreed; "I like 2"; then "continue until you're done").

1. The question it answers: how strict is the ratchet now (step 0-8), and what did each week do to it?
2. State it owns: `ratchet_state`, `ratchet_weeks` (migration 142), written only here.
3. Interpretation: whether a Monday-Sunday week was clean:
   - no serious confirmed incident; at most one minor one, two if a short training session was verified that week;
   - every planned full session verified, or off for health or an exemption; one off for plans counts when its make-up (the training
     plan's own, on the first free day) was verified the same week, or fell outside the week (no free day was left); a missed one not made
     up by Sunday breaks the week (and is not counted again as its minor incident).
   Weeks alternate from the first one: add week (not clean: +1 step; clean: nothing), rest week (clean: -1 step; not clean: nothing). A week
   with every day paused (no lock, vacation) doesn't count. Steps are kept at a release.
4. Read API: `get_ratchet_level(core, user_id)`, `get_ratchet_status(core, user_id, now, zone)` (a line for the evening summary).
5. Events: `ratchet.week_decided`.
6. It never touches health, plans, lock time or the release; each step is applied by its own module through the level (STEPS).
7. No timeout-bearing state: an undecided past week is decided at the next pass.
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

__all__ = ["Ratchet", "get_ratchet_level", "get_ratchet_level_in_transaction", "get_ratchet_status", "STEPS", "MINOR", "DECIDE_AT", "MAX_LEVEL", "week_is_clean"]

logger = logging.getLogger(__name__)

# The order, mildest first (owner, 2026-12-20: "decide the order"); the last one added is the first one removed.
STEPS = (
    "a stricter tone from your keyholder",
    "one more photo check-in a week",
    "sets of lines 10 lines longer",
    "20 % less time to answer check-ins",
    "a photo check-in every day",
    "one more obedience task every day",
    "hygiene openings 10 minutes shorter (never under 20)",
    "one planned hygiene opening fewer a week (never under 3)",
)
MAX_LEVEL = len(STEPS)
# Option B (owner, 2026-12-20: "I think B is fine"): these break a week only from the second one (the third with a verified short session).
MINOR = frozenset({"OBEDIENCE_TASK_MISSED", "DETECTION_UNANSWERED", "CHECKIN_MISSED_FIRST", "CHECKIN_INSUFFICIENT", "STATUS_REPORT_LATE",
                   "HYGIENE_PICTURE_MISSING", "HYGIENE_LATE_SHORT", "LOCK_RENEWAL_DELAYED"})
NOT_COUNTED = frozenset({"CHECKIN_REPEATED_NONCOMPLIANCE"})       # its misses already count on their own (as in the daily evaluation)
DECIDE_AT = time(3, 0)          # Monday 03:00: Sunday's evaluation and its late confirmations are in
_EXCUSED = ("health_or_safety", "exemption")
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def get_ratchet_level(core: CoreDatabase, user_id: str) -> int:
    """Read-only: the ratchet's step now (0 when it never started). Fails to 0 (never stricter by accident)."""
    try:
        with core.transaction() as tx:
            row = tx.fetch_one("SELECT level FROM ratchet_state WHERE user_id = ?", (user_id,))
        return int(row["level"]) if row else 0
    except Exception:
        log_fallback(logger, "The ratchet step could not be read; 0 is used (never stricter by accident).")
        return 0


def get_ratchet_level_in_transaction(tx: Transaction, user_id: str) -> int:
    """The same read inside a consumer's transaction (lines)."""
    row = tx.fetch_one("SELECT level FROM ratchet_state WHERE user_id = ?", (user_id,))
    return int(row["level"]) if row else 0


def _monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _span(week_start: date) -> str:
    end = week_start + timedelta(days=6)
    return (f"{week_start.day}-{end.day} {_MONTHS[end.month - 1]}" if week_start.month == end.month else
            f"{week_start.day} {_MONTHS[week_start.month - 1]} - {end.day} {_MONTHS[end.month - 1]}")


def get_ratchet_status(core: CoreDatabase, user_id: str, now: datetime, zone) -> str | None:
    """Read-only: one line for the evening summary (what this week can do), or None before the ratchet started."""
    with core.transaction() as tx:
        state = tx.fetch_one("SELECT level, first_week FROM ratchet_state WHERE user_id = ?", (user_id,))
    if state is None:
        return None
    week = _monday(now.astimezone(zone).date())
    first = date.fromisoformat(state["first_week"])
    if week < first:
        return f"ratchet {state['level']}/{MAX_LEVEL}: it starts on Monday {first.day} {_MONTHS[first.month - 1]}"
    add = ((week - first).days // 7) % 2 == 0
    level = int(state["level"])
    return (f"ratchet {level}/{MAX_LEVEL}, add week: a clean week keeps it at {level}, otherwise step {min(level + 1, MAX_LEVEL)} comes"
            if add else f"ratchet {level}/{MAX_LEVEL}, rest week: a clean week takes it down to {max(level - 1, 0)}")


def week_is_clean(*, incidents: list[str], short_done: bool, training_ok: bool) -> tuple[bool, int, int]:
    """(clean, serious, minor) for a week's confirmed incident rule groups."""
    counted = [r for r in incidents if r not in NOT_COUNTED]
    minor = sum(1 for r in counted if r in MINOR)
    serious = len(counted) - minor
    return serious == 0 and minor <= (2 if short_done else 1) and training_ok, serious, minor


class Ratchet:
    def __init__(self, core: CoreDatabase, *, user_id: str, zone, first_week: date, incidents, outcomes, makeups, paused_days) -> None:
        """Ports (read-only): `incidents(start, end) -> [rule group]` (confirmed, created in [start, end)); `outcomes(lo, hi) -> {date:
        {catalog_key, status, outcome}}` (obedience.get_training_outcomes); `makeups(lo, hi) -> {origin date: make-up date}`
        (training.get_makeups); `paused_days(lo, hi) -> int` paused evaluated days of the week (system.daily_evaluation)."""
        self._core, self.user_id, self._zone, self._first = core, user_id, zone, first_week
        self._incidents, self._outcomes, self._makeups, self._paused = incidents, outcomes, makeups, paused_days

    def start(self, now: datetime) -> None:
        apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "INSERT OR IGNORE INTO ratchet_state (user_id, level, first_week, updated_at) VALUES (?, 0, ?, ?)",
            (self.user_id, self._first.isoformat(), _iso(now))))

    def _training_ok(self, lo: date, hi: date) -> tuple[bool, bool]:
        """(every full session done or covered, a short session verified)."""
        found = self._outcomes(lo.isoformat(), hi.isoformat())
        makeups = self._makeups(lo.isoformat(), hi.isoformat())
        short = any(str(o["catalog_key"]).startswith("training:short:") and o["status"] == "passed" for o in found.values())
        ok = True
        for day, o in found.items():
            if str(o["catalog_key"]).startswith("training:short:") or o["status"] == "passed":
                continue
            if (o["status"] == "cancelled" and o.get("outcome") in _EXCUSED) or o.get("outcome") == "missed_unlocked":
                continue                                              # D255: missed while unlocked costs nothing
            made = makeups.get(day)
            if made is not None and lo.isoformat() <= made <= hi.isoformat():
                ok = ok and (found.get(made) or {}).get("status") == "passed"      # made up the same week: the make-up decides
            elif not (o["status"] == "cancelled" and o.get("outcome") == "plans"):
                ok = False                    # missed, and not made up by Sunday (plans with no free day left count as done)
        return ok, short

    def tick(self, now: datetime) -> bool:
        """Decides the newest finished week that is not decided yet (Monday from DECIDE_AT). True when one was decided."""
        local = now.astimezone(self._zone)
        week = _monday(local.date()) - timedelta(days=7)
        if local.date().weekday() == 0 and local.time() < DECIDE_AT:
            week -= timedelta(days=7)
        if week < self._first:
            return False
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM ratchet_weeks WHERE user_id = ? AND week_start = ?", (self.user_id, week.isoformat())):
                return False
        lo, hi = week, week + timedelta(days=6)
        start = datetime.combine(lo, time(0, 0), tzinfo=self._zone)
        end = datetime.combine(hi + timedelta(days=1), time(0, 0), tzinfo=self._zone)
        counted = self._paused(lo.isoformat(), hi.isoformat()) < 7
        training_ok, short = self._training_ok(lo, hi)
        clean, serious, minor = week_is_clean(incidents=self._incidents(start, end), short_done=short, training_ok=training_ok)
        add = ((week - self._first).days // 7) % 2 == 0

        def write(tx: Transaction, _s: object) -> int | None:
            if tx.fetch_one("SELECT 1 FROM ratchet_weeks WHERE user_id = ? AND week_start = ?", (self.user_id, week.isoformat())):
                return None
            row = tx.fetch_one("SELECT level FROM ratchet_state WHERE user_id = ?", (self.user_id,))
            level = int(row["level"]) if row else 0
            change = 0 if not counted else (1 if add and not clean and level < MAX_LEVEL else -1 if not add and clean and level > 0 else 0)
            after = level + change
            tx.execute("INSERT INTO ratchet_state (user_id, level, first_week, updated_at) VALUES (?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                       "level = excluded.level, updated_at = excluded.updated_at", (self.user_id, after, self._first.isoformat(), _iso(now)))
            tx.execute("INSERT INTO ratchet_weeks (user_id, week_start, kind, counted, clean, serious, minor, short_done, training_ok, change, "
                       "level_after, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (self.user_id, week.isoformat(), "add" if add else "rest", int(counted), int(clean), serious, minor, int(short),
                        int(training_ok), change, after, _iso(now)))
            write_event(tx, DomainEvent(event_type="ratchet.week_decided", source_module="ratchet", occurred_at=now, payload={
                "user_id": self.user_id, "week_start": week.isoformat(), "span": _span(week), "kind": "add" if add else "rest",
                "counted": counted, "clean": clean, "serious": serious, "minor": minor, "training_ok": training_ok, "change": change,
                "level_after": after, "step": STEPS[after - 1] if change > 0 else STEPS[level - 1] if change < 0 else None}))
            return change

        change = apply_transition(self._core, write=write)
        if change is None:
            return False
        decision("ratchet", "A week was decided.", week_start=week.isoformat(), clean=clean, change=change)
        return True

    async def loop(self, *, now, interval_seconds: float = 900.0) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick, now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The ratchet pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
