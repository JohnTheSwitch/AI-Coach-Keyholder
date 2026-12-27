"""
training/service.py

His training plan in the bot (owner, 2026-11-15; work queue Q4c; migration 071). The plan (training/plan.py) decides the day's session, and the
session becomes that day's obedience task (obedience/service.py asks `day_task`):

- Saturday: full leg day, A and B alternating (whichever he did not do last).  Sunday: full upper body.
- One short session on Monday or Thursday: legs in an odd ISO week, upper body in an even one. On Monday morning the bot asks which day;
  no answer means Thursday. Never legs on Friday or Sunday (the schedule never puts them there).
- Another wearer's plan has its own days (owner, 2026-11-17): `Plan.legs_day`, `upper_day`, `short_days`; the same rules on those days.
- Full sessions are mandatory (a missed one goes the obedience way: asked to explain, unexplained = a Warning and 20 lines). The short
  session is optional ("skip it and continue at the weekend"): missing it costs nothing.
- Weights: his current weight per exercise (`training_weights`, the plan's start weight until he logs). The first two leg days run the
  plan's return-from-break rule (squat 95 kg, the rest -10 %, one set fewer); every 7th week is a deload week (half the sets).
  After 14 days without legs or without upper body, that part's next session is lighter the same way.
- `log squat 105 4x9` or `log squat 105 10,10,9,10` (pull-ups and other body-weight work: `log pullups 8,8,7`): when every set reaches the
  top of the range, the next session gets +step (2.5 kg on the bar, one plate on the machines). Owner, 2026-12-06 (D129): also sets at
  different weights (`log bench 75x5 75x4 60x10`), added weight (`log pullups +15 7,6,5`), exercises outside the plan, several lines.

Proof: a Chaster photo of the gym after the session (owner, 2026-11-15; Chaster's code shown as usual). Nothing here changes lock time or acts on the lock.
"""

from __future__ import annotations

import logging
import math
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from notifications.queue import enqueue_in_transaction
from training.how_to import how_to
from training.plan import DAY_NAMES, NO_LOAD, OWNER_PLAN, Exercise, Plan, _load, sets_text, short_name

# D114 (owner, 2026-12-05, "Plans move it"; live: no workout verified 17 Nov - 5 Dec, three of eight sessions taken off for plans): an
# excused full session keeps coming back on the next free day, even when plans hit the make-up too, until it is done or this many calendar
# days have passed since the day it was planned for (was 3 usable days, D87). An owed make-up also takes the day of the week's optional short
# session. MAKEUP_LOOKBACK bounds how far back an origin may lie.
MAKEUP_WINDOW_DAYS = 7
MAKEUP_LOOKBACK = 14
_EXCUSED = {("skipped", "no_free_slot"), ("cancelled", "plans"), ("cancelled", "exemption")}   # never health or safety: that cancels it
SHORT_BY_DONE_FROM = date(2026, 12, 7)     # owner, 2026-11-30: the first week whose short session follows what he did
logger = logging.getLogger("ai_coach_keyholder.training")

__all__ = ["TrainingPlan", "TrainingDay", "named_exercises", "DELOAD_EVERY_WEEKS", "RETURN_LEG_DAYS"]

DELOAD_EVERY_WEEKS = 7
RETURN_LEG_DAYS = 2
BREAK_DAYS = 14          # this long without a body part and its next session is lighter
EXTRA_WORDS = frozenset({"extra training", "extra workout", "extra session", "extra training session", "fourth session",
                         "trénink navíc", "trenink navic", "extra trénink", "extra trenink"})
# Live, 2026-12-03 07:52: "I wanna workout today" went to the model, which told him to "go for a run" although a short session was planned
# that day. A plain wish to train today is answered by code from the plan, and it never plans anything itself (`extra training` does).
_WANT = re.compile(
    r"^(?:i\s+(?:really\s+)?(?:want|wanna|would\s+like|'d\s+like|feel\s+like)\s+(?:to\s+)?|(?:can|could|may)\s+i\s+|"
    r"(?:dnes(?:ka)?\s+)?(?:chci|chtěl\s+bych|chtel\s+bych|můžu|muzu)\s+(?:si\s+)?(?:dnes(?:ka)?\s+)?)"
    r"(?:work\s*out|train|exercise|lift|do\s+a\s+workout|hit\s+the\s+gym|go\s+to\s+the\s+gym|go\s+train|"
    r"(?:za)?cvičit|(?:za)?cvicit|trénovat|trenovat|jít\s+cvičit|jit\s+cvicit)"
    r"(?:\s+(?:today|now|tonight|this\s+evening|dnes|dneska|teď|ted))?(?:\s+(?:please|pls|prosím|prosim))?$")


def wants_to_train(text: str) -> bool:
    """A short message saying he wants to train today ("I wanna workout today", "can I train?", "chci dneska cvičit")."""
    return bool(_WANT.match(" ".join((text or "").lower().split()).strip(" .!?")))




@dataclass(frozen=True)
class TrainingDay:
    key: str                # "training:legs_a" ... ("training:short:..." when optional)
    text: str               # the Chaster task (proof)
    details: str            # the session in the DM
    optional: bool


def get_planned_sessions(core, user_id: str, start: str, end: str) -> dict[str, str]:
    """Read-only: local date -> session key of the sessions the plan gave from `start` to `end` (inclusive local dates)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date BETWEEN ? AND ? "
                            "AND local_date NOT IN (SELECT extra_date FROM training_weeks WHERE user_id = ? AND extra_date IS NOT NULL)",
                            (user_id, start, end, user_id))
    return {r["local_date"]: r["session_key"] for r in rows}


def get_makeups(core, user_id: str, start: str, end: str) -> dict[str, str]:
    """Read-only (D254, the ratchet): origin local date -> the local date its make-up was planned on, for origins from `start` to `end`."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT local_date, makeup_of FROM training_sessions WHERE user_id = ? AND makeup_of BETWEEN ? AND ?",
                            (user_id, start, end))
    return {r["makeup_of"]: r["local_date"] for r in rows}


def get_top_weights(core, user_id: str, start: str, end: str) -> list[dict]:
    """Read-only (D115, the Sunday review's chart): {exercise, date, weight} with the heaviest logged weight per exercise and day, `start`
    to `end` inclusive (dates of `logged_at`, UTC: close enough for a weekly chart)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT exercise, substr(logged_at, 1, 10) AS d, MAX(weight) AS w FROM training_logs WHERE user_id = ? "
                            "AND weight IS NOT NULL AND substr(logged_at, 1, 10) BETWEEN ? AND ? GROUP BY exercise, d ORDER BY d",
                            (user_id, start, end))
    return [{"exercise": r["exercise"], "date": r["d"], "weight": r["w"]} for r in rows]


def get_raises(core, user_id: str, lo: str, hi: str) -> int:
    """Read-only: how many exercises earned a weight increase between the UTC instants `lo` and `hi` (owner, 2026-11-15: getting stronger
    pays). One per exercise, and only at a weight no lower than any earlier log of that exercise (a lighter weight with top reps is not
    progress)."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT COUNT(DISTINCT l.exercise) AS n FROM training_logs l WHERE l.user_id = ? AND l.raised_to IS NOT NULL "
                           "AND l.logged_at >= ? AND l.logged_at < ? AND NOT EXISTS (SELECT 1 FROM training_logs e WHERE e.user_id = l.user_id "
                           "AND e.exercise = l.exercise AND e.logged_at < l.logged_at AND e.weight > l.weight)", (user_id, lo, hi))
    return int(row["n"])


class TrainingPlan:
    def __init__(self, core: CoreDatabase, *, user_id: str, free_time: Callable[[datetime], bool], today: Callable[[datetime], date],
                 plan: Plan | Callable[[], Plan | None] = OWNER_PLAN) -> None:
        self._core = core
        # Owner, 2026-11-17: another wearer's own plan (approved by them, custom_tasks/); None while they have none (no sessions at all).
        self._plan = plan
        self.user_id = user_id
        self._free_time = free_time
        self.after_today: Callable[[datetime], object] | None = None   # obedience: switch today's planned task to the short session
        self.today_open: Callable[[datetime], bool] | None = None      # obedience: today's task is not out yet (none, or only planned)
        # Live, 2026-11-28: the leg day A/B and the return-from-break count went by sessions PLANNED, so a leg day skipped while he was
        # unlocked counted as done. `done_on(local_date)` (obedience.get_verified_training): True when that day's session was verified.
        self.done_on: Callable[[str], bool] | None = None
        # Owner, 2026-11-30 (make-ups): `outcome_on(local_date)` -> {"status", "outcome"} of that day's training task, or None.
        self.outcome_on: Callable[[str], dict | None] | None = None
        # Owner, 2026-12-01 ("Sleep-aware days"): `short_night(day)` -> True after a night under 6 h asleep (health_data, from the screenshot).
        self.short_night: Callable[[date], bool] | None = None
        self._today = today

    @property
    def plan(self) -> Plan | None:
        return self._plan() if callable(self._plan) else self._plan

    # ------------------------------------------------------------------ the day's session (asked by the obedience planner)

    def day_task(self, day: date) -> TrainingDay | None:
        plan = self.plan
        session = self._session_for(day)
        if session is None or plan is None:
            return None
        optional = session.endswith("_short")
        made_up = None if optional else self._makeup_for(day)
        new = [] if plan is OWNER_PLAN else self._first_time(plan, day, plan.sessions[session][1])
        self._record(day, session, makeup_of=made_up[1] if made_up is not None else None)
        title, keys = plan.sessions[session]
        deload = self._deload_week(day)
        first_ones = session.startswith("legs") and self._leg_days_before(day) < RETURN_LEG_DAYS
        rusty = self._after_a_break(plan, day, session.startswith("legs"))
        returning = first_ones or rusty
        lines = [f"**{title}**" + (" (deload week: half the sets)" if deload else "") + ("" if not returning else " (back after a break: lighter)" if rusty or plan.return_squat is not None else
                                                                                                    " (your first ones: a little easier)")]
        if session in plan.warm_up:
            lines.append(plan.warm_up[session])
        for key in keys:
            lines.append("- " + self._line(plan.exercises[key], deload=deload, returning=returning, plan=plan))
        if new:
            lines += ["How it's done:"] + [f"- {short_name(plan.exercises[key])}: {how_to(plan.exercises[key].name)}" for key in new]
        if plan is OWNER_PLAN:
            lines.append("Keep 1-2 reps in reserve on squats, deadlifts and bench; isolation work close to failure. "
                         "Log your sets here: `log squat 105 4x9`; different weights: `log bench 75x5 75x4 60x10`; added weight: "
                         "`log pullups +15 7,6,5`; anything else you do: `log dips 10,8`. Several lines in one message work too.")
        else:
            first = plan.exercises[keys[0]]
            reps = f"{first.low} minutes" if first.unit == "min" else ", ".join([str(first.low)] * first.sets)
            load = f"{self.weight(first.key):g} {first.unit.split('/')[0]} " if first.unit not in NO_LOAD else ""
            lines.append("Stop each set with 1-2 good reps left. When you've done it, tell me what you managed, the way you talk, and I keep track: "
                         f"\"Done. {short_name(first)} {load}{reps}\".")             # D172: no `log` command needed
        if optional:
            lines.append("This short session is optional: if it doesn't fit today, skip it. The week bonus needs one of this week's short "
                         "sessions." if plan.short_kinds else "This short session is optional: if it doesn't fit today, skip it and go again "
                         "at the weekend." if plan is OWNER_PLAN else "This short session is optional: if it doesn't fit today, skip it.")
        if made_up is not None:
            lines.insert(1, f"Make-up for the session of {date.fromisoformat(made_up[1]).strftime('%a %d %b')}, which couldn't happen then. "
                            "It isn't optional: missing it counts as a missed task. A health or safety need always cancels it.")
        name = title.split(":")[0]
        return TrainingDay(key=f"training:{'short:' if optional else ''}{session}",
                           text=f"Workout done: {name}. {plan.proof}",           # owner, 2026-11-15: voters see this; brief, no code mention
                           details="\n".join(lines), optional=optional)

    def _first_time(self, plan: Plan, day: date, keys) -> list[str]:
        """D173: the exercises of this session that were in none of their sessions before `day` and that have instructions."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT DISTINCT session_key FROM training_sessions WHERE user_id = ? AND local_date < ?", (self.user_id, day.isoformat()))
        seen = {k for r in rows if r["session_key"] in plan.sessions for k in plan.sessions[r["session_key"]][1]}
        return [k for k in keys if k not in seen and how_to(plan.exercises[k].name) is not None]

    def is_training_day_now(self, now: datetime) -> bool:
        """Read-only: today (local) has a session (earn the release: the session is then the release task)."""
        return self.is_training_day(self._today(now))

    def is_training_day(self, day: date) -> bool:
        """Read-only: the plan has a session that day (owner, 2026-11-15: the coach then proposes no separate workout)."""
        return self._session_for(day) is not None

    def _session_for(self, day: date) -> str | None:
        plan = self.plan
        if plan is None:
            return None
        weekday = day.weekday()
        if weekday == plan.legs_day:
            return self._next_legs(day)
        if weekday == plan.upper_day:
            return "upper"
        fixed = self._fixed_kind(day)
        if fixed is not None:
            # D135 (owner, 2026-12-06): this day has its own optional short session of one kind, every week. An owed make-up of the same
            # kind comes first; no optional session after a short night.
            made_up = self._makeup_for(day)
            if made_up is not None:
                return made_up[0]
            if self._slept_badly(day):
                return None
            return f"{self._next_legs(day)}_short" if fixed == "legs" else "upper_short"
        if weekday in plan.short_days and (len(plan.short_days) == 1
                                           or self._short_day(day) == ("mon" if weekday == plan.short_days[0] else "thu")):
            # Owner, 2026-12-01: with legs on Friday, a short leg session on the Thursday before would be legs two days running; it is
            # upper body then (the same spacing rule as make-ups and extra sessions).
            made_up = self._makeup_for(day)
            if made_up is not None:
                return made_up[0]       # D114: a full session that is owed comes before the optional short one
            if self._slept_badly(day):
                return None             # owner, 2026-12-01 ("Sleep-aware days"): no optional session after a short night
            legs_week = self._short_kind(day) == "legs" and weekday != (plan.legs_day - 1) % 7
            return f"{self._next_legs(day)}_short" if legs_week else "upper_short"
        kind = self._moved_on(day) or (None if weekday in plan.busy_days else self._extra_on(day))
        if kind is not None:
            return f"{self._next_legs(day)}_short" if kind == "legs" else "upper_short"
        made_up = self._makeup_for(day)
        return made_up[0] if made_up is not None else None

    # ------------------------------------------------------------------ make-ups (owner, 2026-11-30: "Owed make-up session")

    def _makeup_for(self, day: date) -> tuple[str, str] | None:
        """(session, origin date) when `day` is a make-up day, else None. A full session that did not happen for an excused reason (no free
        slot, plans, an exemption; never health or safety) comes back on the first day within MAKEUP_WINDOW_DAYS that has no full session
        of its own (it replaces the week's optional short session when it falls on that day); never legs within 2 days of a
        leg day or before the full leg day. A make-up skipped for an excused reason tries the next day. Missing it counts like any missed
        task (it is not optional). Short sessions are optional and are never made up."""
        plan = self.plan
        if plan is None or self.outcome_on is None:
            return None
        with self._core.transaction() as tx:
            same = tx.fetch_one("SELECT session_key, makeup_of FROM training_sessions WHERE user_id = ? AND local_date = ? AND makeup_of IS NOT NULL",
                                (self.user_id, day.isoformat()))
        if same is not None:
            return same["session_key"], same["makeup_of"]   # also on a busy day Claude filed it on (D130, `training-today`)
        if day.weekday() in plan.busy_days:
            return None
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM training_sessions WHERE user_id = ? AND local_date = ?", (self.user_id, day.isoformat())):
                return None                                     # the day already has its own session (planned already, short or not)
            origins = tx.fetch_all("SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date >= ? AND local_date < ? "
                                   "AND makeup_of IS NULL AND session_key NOT LIKE '%_short' ORDER BY local_date",
                                   (self.user_id, (day - timedelta(days=MAKEUP_LOOKBACK)).isoformat(), day.isoformat()))
            regular = {r["local_date"]: r["session_key"] for r in tx.fetch_all(
                "SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date >= ? AND local_date < ? AND makeup_of IS NULL",
                (self.user_id, (day - timedelta(days=MAKEUP_LOOKBACK)).isoformat(), day.isoformat()))}
            tries = {r["makeup_of"]: [t["local_date"] for t in tx.fetch_all(
                "SELECT local_date FROM training_sessions WHERE user_id = ? AND makeup_of = ? AND local_date < ?", (self.user_id, r["makeup_of"], day.isoformat()))]
                for r in tx.fetch_all("SELECT DISTINCT makeup_of FROM training_sessions WHERE user_id = ? AND makeup_of IS NOT NULL", (self.user_id,))}
        for origin in origins:
            if not self._excused(origin["local_date"]):
                continue
            if any(not self._excused(d) for d in tries.get(origin["local_date"], [])):
                continue                                        # already made up (done, failed or missed): once only
            legs = origin["session_key"].startswith("legs")
            fixed = self._fixed_kind(day)
            if fixed is not None and (fixed == "legs") != legs:
                continue                                        # D135: a short day of the other kind ("Same split")
            # Owner, 2026-12-01: once the next regular full session of the same kind has come, the make-up is no longer owed (no catching
            # up a leg day a week later on top of the new one).
            if any(origin["local_date"] < d and not k.endswith("_short") and k.startswith("legs") == legs for d, k in regular.items()):
                continue
            if (day - date.fromisoformat(origin["local_date"])).days > MAKEUP_WINDOW_DAYS:
                continue                                        # its week ran out
            if legs and not self._legs_ok(day):
                continue
            return (self._next_legs(day) if legs else origin["session_key"]), origin["local_date"]
        return None

    def next_makeup_day(self, origin: str, after: date) -> date | None:
        """Owner, 2026-12-06 ("Bot picks the day, names it"): read-only, the day after `after` on which the excused full session of `origin` is
        expected as a make-up, or None (its week runs out, the next session of its kind comes first, or an older make-up takes the days). A
        forecast: free time and new plans can still move it."""
        plan = self.plan
        if plan is None:
            return None
        start = date.fromisoformat(origin)
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT session_key FROM training_sessions WHERE user_id = ? AND local_date = ? AND makeup_of IS NULL",
                               (self.user_id, origin))
        if row is None or row["session_key"].endswith("_short"):
            return None
        legs = row["session_key"].startswith("legs")
        own_day = plan.legs_day if legs else plan.upper_day
        for k in range(1, MAKEUP_WINDOW_DAYS + 1):
            day = after + timedelta(days=k)
            if (day - start).days > MAKEUP_WINDOW_DAYS:
                return None
            if day.weekday() == own_day and day > start:
                return None                                     # the next regular session of its kind comes first: no longer owed
            if day.weekday() in (plan.legs_day, plan.upper_day):
                continue                                        # a day with a full session of its own
            made = self._makeup_for(day)
            if made is not None and made[1] == origin:
                return day
        return None

    def makeup_origin(self, day: date) -> str | None:
        """Read-only: the date whose session `day` makes up, or None."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT makeup_of FROM training_sessions WHERE user_id = ? AND local_date = ? AND makeup_of IS NOT NULL",
                               (self.user_id, day.isoformat()))
        return row["makeup_of"] if row is not None else None

    def _fixed_kind(self, day: date) -> str | None:
        """D135: "legs" or "upper" when the plan gives this weekday its own short session of that kind, else None."""
        plan = self.plan
        return dict(plan.short_kinds).get(day.weekday()) if plan is not None and plan.short_kinds else None

    def _slept_badly(self, day: date) -> bool:
        try:
            return bool(self.short_night is not None and self.short_night(day))
        except Exception:
            logger.exception("Last night's sleep could not be read; the day goes as planned.")
            return False

    def _excused(self, local_date: str) -> bool:
        try:
            o = self.outcome_on(local_date) if self.outcome_on is not None else None
        except Exception:
            logger.exception("A training outcome could not be read; no make-up from it.")
            return False
        return o is not None and (o.get("status"), o.get("outcome")) in _EXCUSED

    def _legs_ok(self, day: date) -> bool:
        if day.weekday() in ((self.plan.legs_day - 1) % 7, self.plan.legs_day, self.plan.upper_day):
            return False
        with self._core.transaction() as tx:
            last = tx.fetch_one("SELECT MAX(local_date) AS d FROM training_sessions WHERE user_id = ? AND local_date < ? AND session_key LIKE 'legs_%'",
                                (self.user_id, day.isoformat()))["d"]
        done = [d for d in ([last] if last else []) if self.done_on is None or self.done_on(d)]
        return not done or (day - date.fromisoformat(done[0])).days >= 2

    # ------------------------------------------------------------------ an extra session on demand

    def _moved_on(self, day: date) -> str | None:
        """A short session moved to this day (owner, 2026-11-16). It stays one of the week's planned sessions (week bonus as before)."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT moved_kind FROM training_weeks WHERE user_id = ? AND moved_date = ?", (self.user_id, day.isoformat()))
        return row["moved_kind"] if row is not None else None

    def _extra_on(self, day: date) -> str | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT extra_kind FROM training_weeks WHERE user_id = ? AND extra_date = ?", (self.user_id, day.isoformat()))
        return row["extra_kind"] if row is not None else None

    def extra(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """`extra training` (owner, 2026-11-16: "I've already done the 3 this week but I have time today, so I can do the fourth"): one more
        short session today, at most one a week. It balances the week as in his workout chat's four-a-week version (legs when the week's
        short session is upper body, and the other way round), but never legs within 2 days of another leg day, on a Friday (Saturday is
        the full leg day) or on a Sunday. Optional like every short session: it earns the short-session bonus when verified, skipping it
        costs nothing, and it is never part of the week bonus. None when the message is not this request."""
        if user_id != self.user_id or self.plan is None:
            return None
        if " ".join((text or "").lower().split()).strip(" .!?") not in EXTRA_WORDS:
            return self._wants(now) if wants_to_train(text) else None
        day = self._today(now)
        if self._session_for(day) is not None:
            return OutgoingMessage(text="You already have a session today. Ask for an extra one on a day without one.")
        if day.weekday() in self.plan.busy_days:
            return OutgoingMessage(text="Not today: you told me this day has no time for training. Ask on another day.")
        if self.today_open is not None and not self.today_open(now):
            return OutgoingMessage(text="Today's task is already out, so the extra session can't take its place. Ask earlier in the day next time.")
        week = f"{day.isocalendar()[0]}-W{day.isocalendar()[1]:02d}"
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT extra_date FROM training_weeks WHERE user_id = ? AND iso_week = ?", (self.user_id, week))
            last_legs = tx.fetch_one("SELECT MAX(local_date) AS d FROM training_sessions WHERE user_id = ? AND local_date < ? "
                                     "AND session_key LIKE 'legs_%'", (self.user_id, day.isoformat()))["d"]
        if row is not None and row["extra_date"]:
            return OutgoingMessage(text="You've had your extra session this week already. One a week.")
        legs_ok = day.weekday() not in ((self.plan.legs_day - 1) % 7, self.plan.upper_day) and (last_legs is None or (day - date.fromisoformat(last_legs)).days >= 2)
        kind = "upper" if self._short_kind(day) == "legs" else "legs"        # the other kind than the week's short session
        if kind == "legs" and not legs_ok:
            kind = "upper"

        def write(tx: Transaction, _s: object) -> bool:
            tx.execute("INSERT OR IGNORE INTO training_weeks (id, user_id, iso_week, short_day, asked_at) VALUES (?, ?, ?, NULL, NULL)",
                       (str(uuid.uuid4()), self.user_id, week))
            done = tx.execute("UPDATE training_weeks SET extra_date = ?, extra_kind = ? WHERE user_id = ? AND iso_week = ? AND extra_date IS NULL",
                              (day.isoformat(), kind, self.user_id, week)).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="training.extra_requested", source_module="training", occurred_at=now,
                                            payload={"local_date": day.isoformat(), "kind": kind}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return OutgoingMessage(text="You've had your extra session this week already. One a week.")
        decision("training", "An extra short session was asked for today.", kind=kind)
        if self.after_today is not None:
            try:
                self.after_today(now)
            except Exception:
                logger.exception("Today's task could not be switched to the extra session.")
        what = "legs" if kind == "legs" else "upper body"
        return OutgoingMessage(text=f"Good. An extra short session today: {what}. It comes as today's task with the details. "
                                    "Verified in Chaster, it earns like any short session.")

    def _wants(self, now: datetime) -> OutgoingMessage:
        """The reply to "I want to work out today": what the plan holds today, read-only; only `extra training` adds a session."""
        plan = self.plan
        day = self._today(now)
        session = self._session_for(day)
        if session is not None:
            name = plan.sessions[session][0].split(":")[0]
            if self.done_on is not None and self.done_on(day.isoformat()):
                return OutgoingMessage(text=f"Good, but today's session ({name}) is already done. Rest is part of the plan.")
            if self.today_open is not None and self.today_open(now):
                return OutgoingMessage(text=f"Good. Today already has a session: {name}. It comes as today's task with the details.")
            return OutgoingMessage(text=f"Good. Today's session is {name}: the details are in today's task. Log your sets here as you go.")
        upcoming = self._next_full_session(day)
        after = f" Your next full session is {upcoming}." if upcoming else ""
        week = f"{day.isocalendar()[0]}-W{day.isocalendar()[1]:02d}"
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT extra_date FROM training_weeks WHERE user_id = ? AND iso_week = ?", (self.user_id, week))
        if day.weekday() in plan.busy_days:
            why = "today is one of your no-training days"
        elif self.today_open is not None and not self.today_open(now):
            why = "today's task is already out"
        elif row is not None and row["extra_date"]:
            why = "you've had your extra session this week"
        else:
            return OutgoingMessage(text="Good. Nothing is planned today. To make it count, send `extra training`: one more short session as "
                                        "today's task, verified in Chaster like any short session (one a week)." + after)
        return OutgoingMessage(text=f"Good. Nothing is planned today and {why}, so it can't count. Train anyway if you have the time." + after)

    def _next_full_session(self, day: date) -> str | None:
        """"tomorrow: Leg day A" or "Saturday: ..." for the next full session within a week (short ones depend on his weekly pick)."""
        for ahead in range(1, 8):
            session = self._session_for(day + timedelta(days=ahead))
            if session is not None and not session.endswith("_short"):
                when = "tomorrow" if ahead == 1 else (day + timedelta(days=ahead)).strftime("%A")
                return f"{when}: {self.plan.sessions[session][0].split(':')[0]}"
        return None

    def _short_kind(self, day: date) -> str:
        """"legs" or "upper" (owner, 2026-11-30: "skipped legs week stays legs"): after a short session he did (verified), the other kind; after one
        he skipped, the same again. Weeks before SHORT_BY_DONE_FROM (already announced) and a plan with no short session yet: odd ISO week = legs."""
        monday = day - timedelta(days=day.weekday())
        parity = "legs" if day.isocalendar()[1] % 2 == 1 else "upper"
        if monday < SHORT_BY_DONE_FROM:
            return parity
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date < ? AND session_key LIKE '%_short' "
                                "AND local_date NOT IN (SELECT extra_date FROM training_weeks WHERE user_id = ? AND extra_date IS NOT NULL) "
                                "ORDER BY local_date DESC", (self.user_id, monday.isoformat(), self.user_id))
        if not rows:
            return parity
        last = "legs" if rows[0]["session_key"].startswith("legs") else "upper"
        done = self.done_on is None or self.done_on(rows[0]["local_date"])
        return ("upper" if last == "legs" else "legs") if done else last      # done: the other kind; skipped: the same again

    def _leg_days_done(self, day: date) -> list[str]:
        """The leg sessions before `day`, newest first, that he actually did (verified); all planned ones when `done_on` isn't wired."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date < ? "
                                "AND session_key LIKE 'legs_%' ORDER BY local_date DESC", (self.user_id, day.isoformat()))
        return [r["session_key"] for r in rows if self.done_on is None or self.done_on(r["local_date"])]

    def _next_legs(self, day: date) -> str:
        """Whichever he did not do last (the plan); a leg day he never did doesn't count (live, 2026-11-28)."""
        done = self._leg_days_done(day)
        return "legs_b" if done and done[0].startswith("legs_a") else "legs_a"

    def _short_day(self, day: date) -> str:
        week = f"{day.isocalendar()[0]}-W{day.isocalendar()[1]:02d}"
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT short_day FROM training_weeks WHERE user_id = ? AND iso_week = ?", (self.user_id, week))
        return (row["short_day"] if row is not None and row["short_day"] else "thu")

    def _record(self, day: date, session: str, *, makeup_of: str | None = None) -> None:
        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("INSERT OR IGNORE INTO training_sessions (user_id, local_date, session_key, created_at, makeup_of) VALUES (?, ?, ?, ?, ?)",
                          (self.user_id, day.isoformat(), session, _iso(datetime.combine(day, datetime.min.time())), makeup_of)).rowcount:
                write_event(tx, DomainEvent(event_type="training.session_planned", source_module="training",
                                            occurred_at=datetime.combine(day, datetime.min.time()),
                                            payload={"local_date": day.isoformat(), "session": session, "makeup_of": makeup_of}))

        apply_transition(self._core, write=write)

    def set_makeup(self, day: date, session: str, origin: str, *, reason: str, now: datetime, busy_ok: bool = False) -> bool:
        """Owner, 2026-12-01 (claude_ops `training-makeup`): the session missed on `origin` is made up on `day`. Only a full session, only on
        a day without one of its own, never on a busy weekday unless `busy_ok` (D130, owner 2026-12-06: "I don't want an obedience task
        today, I have a workout", chose "Workout is today's task": Claude's `training-today`). True when it was set."""
        plan = self.plan
        if plan is None or session not in plan.sessions or session.endswith("_short") or (day.weekday() in plan.busy_days and not busy_ok):
            return False

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM training_sessions WHERE user_id = ? AND local_date = ?", (self.user_id, day.isoformat())):
                return False
            tx.execute("INSERT INTO training_sessions (user_id, local_date, session_key, created_at, makeup_of) VALUES (?, ?, ?, ?, ?)",
                       (self.user_id, day.isoformat(), session, _iso(now), origin))
            write_event(tx, DomainEvent(event_type="training.session_planned", source_module="training", occurred_at=now,
                                        payload={"local_date": day.isoformat(), "session": session, "makeup_of": origin, "reason": reason}))
            return True

        return bool(apply_transition(self._core, write=write))

    def correct_session(self, day: date, session: str, *, reason: str, now: datetime) -> bool:
        """Owner, 2026-11-28: a day's session recorded as one thing but done as another (the task had already gone out as "Leg day A", he
        did B as the plan says). Only a leg day to a leg day; the old key stays in the event. True when it changed."""
        if not session.startswith("legs_"):
            return False

        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT session_key FROM training_sessions WHERE user_id = ? AND local_date = ?", (self.user_id, day.isoformat()))
            if row is None or row["session_key"] == session or not row["session_key"].startswith("legs_"):
                return False
            tx.execute("UPDATE training_sessions SET session_key = ? WHERE user_id = ? AND local_date = ?", (session, self.user_id, day.isoformat()))
            write_event(tx, DomainEvent(event_type="training.session_corrected", source_module="training", occurred_at=now,
                                        payload={"local_date": day.isoformat(), "from": row["session_key"], "to": session, "reason": reason}))
            return True

        return bool(apply_transition(self._core, write=write))

    def _deload_week(self, day: date) -> bool:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT MIN(local_date) AS first FROM training_sessions WHERE user_id = ?", (self.user_id,))
        if row is None or row["first"] is None:
            return False
        weeks = (day - date.fromisoformat(row["first"])).days // 7
        return weeks % DELOAD_EVERY_WEEKS == DELOAD_EVERY_WEEKS - 1

    def _leg_days_before(self, day: date) -> int:
        return len(self._leg_days_done(day))

    def _after_a_break(self, plan: Plan, day: date, legs: bool) -> bool:
        """Legs or upper body trained before, but not in the last `BREAK_DAYS` days: a verified session or a logged exercise counts."""
        keys = {k for name, (_, ks) in plan.sessions.items() if name.startswith("legs") == legs for k in ks}
        with self._core.transaction() as tx:
            sessions = tx.fetch_all("SELECT local_date, session_key FROM training_sessions WHERE user_id = ? AND local_date < ?",
                                    (self.user_id, day.isoformat()))
            logs = tx.fetch_all("SELECT substr(logged_at, 1, 10) AS d, exercise FROM training_logs WHERE user_id = ? AND logged_at < ?",
                                (self.user_id, day.isoformat()))
        done = [r["local_date"] for r in sessions if r["session_key"].startswith("legs") == legs
                and (self.done_on is None or self.done_on(r["local_date"]))]
        done += [r["d"] for r in logs if r["exercise"] in keys]
        return bool(done) and (day - date.fromisoformat(max(done))).days >= BREAK_DAYS

    def weight(self, key: str) -> float:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT weight FROM training_weights WHERE user_id = ? AND exercise = ?", (self.user_id, key))
        if row is not None:
            return float(row["weight"])
        plan = self.plan
        return float(plan.exercises[key].start) if plan is not None and key in plan.exercises else 0.0

    def _line(self, ex: Exercise, *, deload: bool, returning: bool, plan: Plan = OWNER_PLAN) -> str:
        sets = ex.sets
        load = self.weight(ex.key)
        if returning:
            sets = max(1, sets - 1)
            load = min(load, plan.return_squat) if ex.key == "squat" and plan.return_squat is not None else (math.floor(load * 0.9 / ex.step) * ex.step if ex.step and ex.unit in ("kg", "kg/hand", "lb", "lb/hand") else load)
        if deload:
            sets = max(1, math.ceil(sets / 2))
        what = sets_text(ex, sets, _load(ex, load, plan.mass))
        note = f" ({ex.note})" if ex.note else ""
        return f"{ex.name}: {what}" + (f", rest {ex.rest}" if ex.rest and ex.rest != "-" else "") + note

    # ------------------------------------------------------------------ Monday: which day is the short session?

    def tick(self, now: datetime) -> None:
        day, plan = self._today(now), self.plan
        if (plan is None or plan.short_kinds or len(plan.short_days) < 2 or day.weekday() != plan.short_days[0]
                or not self._free_time(now)):
            return                                              # D135: with fixed short days there is nothing to choose
        later = DAY_NAMES[plan.short_days[1]]
        week = f"{day.isocalendar()[0]}-W{day.isocalendar()[1]:02d}"
        row_id = str(uuid.uuid4())
        kind = "legs" if self._short_kind(day) == "legs" else "upper body"

        def write(tx: Transaction, _s: object) -> bool:
            if not tx.execute("INSERT OR IGNORE INTO training_weeks (id, user_id, iso_week, short_day, asked_at) VALUES (?, ?, ?, NULL, ?)",
                              (row_id, self.user_id, week, _iso(now))).rowcount:
                return False
            enqueue_in_transaction(tx, user_id=self.user_id, kind="training", dedupe_key=f"training:week:{week}", now=now,
                                   text=(f"This week's short session is {kind}. Today or {later}? No answer means {later}. "
                                         "Time for one more this week? Write `extra training` on that day."),
                                   actions=(ActionSpec(action_id=f"training:mon:{row_id}", label="Today"),
                                            ActionSpec(action_id=f"training:thu:{row_id}", label=later)))
            return True

        if apply_transition(self._core, write=write):
            decision("training", "Asked which day this week's short session is.", week=week)

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        if user_id != self.user_id or action not in ("mon", "thu"):
            return "That isn't one of the options."

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE training_weeks SET short_day = ? WHERE id = ? AND user_id = ? AND short_day IS NULL",
                              (action, row_id, user_id)).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="training.short_day_chosen", source_module="training", occurred_at=now,
                                            payload={"short_day": action}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "That's already decided for this week."
        if action == "mon" and self.after_today is not None:
            try:                    # bug fix 2026-11-16: today's task was already planned (an erotic one) when he chose "Today"
                self.after_today(now)
            except Exception:
                logger.exception("Today's task could not be switched to the short session.")
        plan = self.plan
        later = DAY_NAMES[plan.short_days[-1]] if plan is not None else "Thursday"
        return "Today, then: it comes in your free time." if action == "mon" else f"{later}, then."

    # ------------------------------------------------------------------ logging sets

    def log(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """`log <exercise> [<kg>] <sets>x<reps> | <r1>,<r2>,...`, also sets at different weights (`log bench 75x5 75x4 60x10`), added
        weight on body-weight work (`log pullups +15 7,6,5`), exercises outside the plan (`log dips 10,8`), and several lines in one
        message (each starting with `log`, or a first line `log` and one exercise per line). None when the message is not a log line."""
        if user_id != self.user_id or not is_log_message(text):
            return None
        plan = self.plan
        if plan is None:
            return None
        entries = _log_entries(text)
        replies = [self._log_one(plan, entry, now) for entry in entries]
        return OutgoingMessage(text="\n".join(replies))

    def log_in_words(self, user_id: str, text: str, now: datetime) -> str | None:
        """D172: the sets another wearer names in an ordinary message. A weight they leave out is the one the plan says. None when there are none."""
        plan = self.plan
        if user_id != self.user_id or plan is None:
            return None
        said = []
        for entry in entries_in_words(plan, text):
            key, name, groups = _parse_entry(plan, entry)
            ex = plan.exercises[key]
            if ex.unit not in NO_LOAD and any(w is None for w, _ in groups):
                groups = [(self.weight(key) if w is None else w, reps) for w, reps in groups]
            all_top, raised = self._write_log(key, ex, groups, at=now, now=now)
            said.append(_logged_text(plan, ex, groups, all_top, raised))
        return "\n".join(said) if said else None

    def _log_one(self, plan: Plan, entry: str, now: datetime) -> str:
        parsed = _parse_entry(plan, entry)
        if parsed is None:
            if plan is OWNER_PLAN:
                return ("I couldn't read that. Write it like `log squat 105 4x9`, `log bench 75x5 75x4 60x10` (different weights) or "
                        "`log pullups +15 7,6,5` (added weight).")
            return ("I couldn't read that. Write it like `log <exercise> <kg> 4x9` or `log <exercise> 8,8,7`. Exercises: "
                    + ", ".join(k.replace("_", " ") for k in plan.exercises) + ".")
        key, name, groups = parsed
        ex = plan.exercises.get(key)
        if ex is None:
            self._write_log(key, None, groups, at=now, now=now)
            listed = "" if plan is OWNER_PLAN else " Exercises: " + ", ".join(k.replace("_", " ") for k in plan.exercises) + "."
            return f"Logged: {name}. It isn't in your plan, so it's kept in your history with no weight to follow.{listed}"
        if ex.unit not in NO_LOAD and any(w is None for w, _ in groups):
            return f"How much weight? Write it like `log {name} {self.weight(key):g} 4x9`."
        all_top, raised = self._write_log(key, ex, groups, at=now, now=now)
        return _logged_text(plan, ex, groups, all_top, raised)

    def _write_log(self, key: str, ex: Exercise | None, groups: list[tuple[float | None, list[int]]], *, at: datetime, now: datetime,
                   reason: str | None = None) -> tuple[bool, float | None]:
        """One log row per weight at `at`. The heaviest weight's sets decide the progression (lighter sets are warm-up or back-off). The
        current weight follows unless a later log of the exercise exists (a past workout filed late never overrides a newer one); an
        exercise outside the plan has no current weight. Returns (every working set at the top, the raised weight or None)."""
        working, reps = _working(groups)
        all_top = ex is not None and bool(reps) and all(r >= ex.high for r in reps)
        raised = (working + ex.step) if all_top and ex.step and working is not None else None
        follow = None
        if ex is not None:
            follow = raised if raised is not None else working if working is not None else (0.0 if ex.unit in NO_LOAD else None)

        def write(tx: Transaction, _s: object) -> None:
            for weight, group_reps in groups:
                top = ex is not None and all(r >= ex.high for r in group_reps)
                tx.execute("INSERT INTO training_logs (id, user_id, logged_at, exercise, weight, reps, all_top, raised_to) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (str(uuid.uuid4()), self.user_id, _iso(at), key, weight, ",".join(map(str, group_reps)), 1 if top else 0,
                            raised if weight == working else None))
            later = tx.fetch_one("SELECT 1 FROM training_logs WHERE user_id = ? AND exercise = ? AND logged_at > ?", (self.user_id, key, _iso(at)))
            if follow is not None and later is None:
                tx.execute("INSERT INTO training_weights (user_id, exercise, weight, updated_at) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT(user_id, exercise) DO UPDATE SET weight = excluded.weight, updated_at = excluded.updated_at",
                           (self.user_id, key, follow, _iso(now)))
            payload = {"exercise": key, "weight": working, "reps": reps, "raised_to": raised, "in_plan": ex is not None}
            if len(groups) > 1:
                payload["sets"] = [{"weight": w, "reps": r} for w, r in groups]
            if at != now:
                payload |= {"logged_for": _iso(at), "reason": reason}
            write_event(tx, DomainEvent(event_type="training.sets_logged", source_module="training", occurred_at=now, payload=payload))

        apply_transition(self._core, write=write)
        return all_top, raised

    def log_past(self, at: datetime, line: str, *, reason: str, now: datetime) -> str | None:
        """Owner, 2026-12-06 ("Make the system know about this workout and change everything that would change the behavioral long term"):
        Claude files sets from his workout app's screenshot for the moment they were done (`line` as after `log `, e.g. `bench 75 5,4`,
        `bench 75x5 75x4 60x10`, `pullups +15 7,6,5`, `dips 10,8`). Never later than now. The weight follows unless a newer log
        exists; a raise filed for a past day pays nothing, because the day's evaluation has already run. None when not understood."""
        plan = self.plan
        parsed = _parse_entry(plan, line) if plan is not None else None
        if parsed is None or at > now:
            return None
        key, _name, groups = parsed
        ex = plan.exercises.get(key)
        if ex is not None and ex.unit not in NO_LOAD and any(w is None for w, _ in groups):
            return None
        _top, raised = self._write_log(key, ex, groups, at=at, now=now, reason=reason)
        decision("training", "Claude filed logged sets for an earlier workout.", exercise=key, logged_for=_iso(at))
        sets = "; ".join(f"{'' if w is None else f'{w:g} x '}{','.join(map(str, r))}" for w, r in groups)
        now_txt = f"; now {self.weight(key):g}" if ex is not None else " (not in the plan)"
        return f"{key} {sets} at {_iso(at)}{now_txt}" + (f" (raised to {raised:g})" if raised is not None else "")


# ---------------------------------------------------------------------------------------------------------- reading a `log` line

_NUM = r"\d+(?:[.,]\d+)?"
_PAIR = rf"(\+?\s*{_NUM})\s*(kg|lbs?|pounds?)?\s*[x×*]\s*(\d+)"
_ENTRY = re.compile(r"^\s*(?P<name>[^\d+]+?)\s+(?P<body>[+\d].*?)\s*$")
_PAIRS = re.compile(rf"^{_PAIR}(?:\s*[,;/ ]\s*{_PAIR})+$", re.IGNORECASE)
_ONE_PAIR = re.compile(rf"^{_PAIR}$", re.IGNORECASE)
_PLAIN = re.compile(rf"^(?:(?P<weight>\+?\s*{_NUM})\s*(?:kg|lbs?|pounds?)?\s+)?(?P<reps>\d+\s*[x×]\s*\d+|\d+(?:\s*[,;/ ]\s*\d+)*)$", re.IGNORECASE)
_LOG_START = re.compile(r"^\s*log(?:\s|:|$)", re.IGNORECASE)


_LEAD = re.compile(r"^(?:(?:and|then|also|plus|log|i|did|i did|i've done|managed|done|finished|today|sir|miss|with|my|the|it's done|all done)\b[\s,:.!]*)+")
_SETS_OF = re.compile(r"(\d+)\s*(?:sets?|rounds?)\s*(?:of|x|with)?\s*(\d+)(?:\s*reps?)?")
_SPLIT = re.compile(r"[\n;]+|(?<=[a-z0-9])[.!]\s+|(?:,|\band\b|\bthen\b)\s*(?=[a-z])")


def named_exercises(plan: Plan, text: str) -> list[str]:
    """D173: the keys of the plan's exercises that a message names, each once, the longest names first ("rowing machine" is not also "row")."""
    folded, out = " ".join(text.lower().replace("\u2019", "'").split()), []
    for name in sorted(plan.aliases, key=len, reverse=True):
        pattern = rf"(?<![a-z-]){re.escape(name)}(?:e?s)?(?![a-z-])"
        if re.search(pattern, folded):
            folded = re.sub(pattern, " ", folded)
            if plan.aliases[name] not in out:
                out.append(plan.aliases[name])
    return out


def entries_in_words(plan: Plan, text: str) -> list[str]:
    """D172: the sets in an ordinary message, as `log` would take them: "Done. Goblet squats 20 lb 12, 10, 10 and push-ups 3 sets of 9" ->
    ["goblet squats 20 lb 12,10,10", "push-ups 3x9"]. Only exercises of the plan, only pieces with numbers; [] for any other message."""
    if not isinstance(text, str) or len(text) > 1500:
        return []
    folded = " ".join(text.lower().replace("\u2019", "'").replace("×", "x").split(" "))
    names = sorted(plan.aliases, key=len, reverse=True)
    timed = "|".join(re.escape(n) for n in names if plan.exercises[plan.aliases[n]].unit == "min")
    counted = "|".join(re.escape(n) for n in names if plan.exercises[plan.aliases[n]].unit != "min")
    start = r"(^|[,.;:!]|\b(?:and|then|plus|also|did|done|i did|with)\b)\s*"              # D174: the number may come first
    if timed:
        folded = re.sub(rf"{start}(\d+)\s*(?:min|mins|minutes?)\s+(?:of |on |at )?(?:the |my |a )?({timed})(?:e?s)?\b", r"; \3 \2 min;", folded)
    if counted:
        folded = re.sub(rf"{start}(\d+\s*(?:sets?|rounds?)\s*of\s*\d+|\d+\s*x\s*\d+)\s+(?:reps? of )?({counted})(?:e?s)?\b"
                        rf"((?:\s+(?:at|with))?\s+\+?{_NUM}\s*(?:kg|lbs?|pounds?))?", lambda m: f"; {m[3]} {m[2]}{m[4] or ''};", folded)
    out = []
    for piece in _SPLIT.split(folded):
        piece = _LEAD.sub("", (piece or "").strip(" .!,:-"))
        name = next((n for n in names if re.match(rf"{re.escape(n)}(?:e?s)?\b", piece)), None)
        if name is None:
            continue
        body = re.sub(rf"^{re.escape(name)}(?:e?s)?\b", "", piece)
        ex = plan.exercises[plan.aliases[name]]
        if ex.unit == "min":
            m = re.search(r"(\d+)\s*(?:min|minutes?|m)\b", body) or re.fullmatch(r"\D*(\d+)\D*", body)
            body = m.group(1) if m else ""
        else:
            body = _SETS_OF.sub(r"\1x\2", re.sub(r"\b(?:at|with|for|per hand|each|a side|per side|per leg|per arm|reps?|of|to|was|were|i did|did)\b|[:()]", " ", re.sub(r"\b(\d+)\s*(?:sets?|rounds?)\s+of\s+(\d+)", r"\1x\2", body)))
            added = re.search(rf"\+\s*({_NUM})\s*(?:kg|lbs?|pounds?)?", body)            # D178: "pull-ups +15 kg 7, 6, 5"
            m = re.search(rf"({_NUM}\s*(?:kg|lbs?|pounds?))", body) if added is None else None
            if added is not None:
                body = f"+{added.group(1)} {body.replace(added.group(0), ' ', 1)}"
            if m is not None and not body.strip().startswith(m.group(1)):       # "3x10 at 20 lb" -> "20 lb 3x10"
                body = f"{m.group(1)} {body.replace(m.group(1), ' ', 1)}"
            body = re.sub(r"\s*,\s*", ",", " ".join(body.split())).strip(" ,.")
            if re.fullmatch(r"\d+(?: \d+)+", body):                     # "15 15 15": three sets, never a weight first
                body = body.replace(" ", ",")
        entry = f"{name} {body}"
        if body and _parse_entry(plan, entry) is not None:
            out.append(entry)
    return out


def is_log_message(text: str | None) -> bool:
    """A DM that logs sets: `log ...`, or a first line `log` followed by one exercise per line."""
    return bool(text) and bool(_LOG_START.match(text)) and bool(_log_entries(text))


def _log_entries(text: str) -> list[str]:
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    if not lines or not _LOG_START.match(lines[0]):
        return []
    if lines[0].lower().rstrip(":").strip() == "log":
        return [_LOG_START.sub("", line, count=1).strip() if _LOG_START.match(line) else line for line in lines[1:]]
    return [_LOG_START.sub("", line, count=1).strip() if _LOG_START.match(line) else line for line in lines]


def _weight(raw: str) -> float:
    return float(raw.replace("+", "").replace(" ", "").replace(",", "."))


def _parse_entry(plan: Plan, entry: str) -> tuple[str, str, list[tuple[float | None, list[int]]]] | None:
    """(exercise key, the name he wrote, [(weight or None, reps), ...] merged by weight in order) or None. A single `AxB` is sets x reps
    (`3x8`) unless A can only be a weight (over 10, a decimal, `+` or `kg`): `75x5` is one set of 5 at 75."""
    m = _ENTRY.match(entry or "")
    if m is None:
        return None
    name = " ".join(m.group("name").strip().lower().rstrip(":").split())
    body = m.group("body").replace("×", "x")
    if not name:
        return None
    sets: list[tuple[float | None, int]] = []
    if _PAIRS.match(body):
        sets = [(_weight(p.group(1)), int(p.group(3))) for p in re.finditer(_PAIR, body, re.IGNORECASE)]
    elif (one := _ONE_PAIR.match(body)) and ("+" in one.group(1) or one.group(2) or re.search(r"[.,]", one.group(1)) or _weight(one.group(1)) > 10):
        sets = [(_weight(one.group(1)), int(one.group(3)))]
    elif plain := _PLAIN.match(body):
        weight = _weight(plain.group("weight")) if plain.group("weight") else None
        raw = plain.group("reps").lower()
        if "x" in raw:
            n, reps = (int(p) for p in raw.split("x"))
            sets = [(weight, reps)] * n
        else:
            sets = [(weight, int(p)) for p in re.split(r"[,;/ ]+", raw) if p]
    if not sets or any(r <= 0 or r > 200 for _w, r in sets) or len(sets) > 30:
        return None
    key = plan.aliases.get(name) or plan.aliases.get(name.replace("_", " ")) or (name if name in plan.exercises else None) \
        or (name.replace(" ", "_") if name.replace(" ", "_") in plan.exercises else None) or name
    groups: dict[float | None, list[int]] = {}
    for w, r in sets:
        groups.setdefault(w, []).append(r)
    return key, name, list(groups.items())


def _working(groups: list[tuple[float | None, list[int]]]) -> tuple[float | None, list[int]]:
    """The heaviest weight and its reps (body weight counts as 0)."""
    return max(groups, key=lambda g: g[0] or 0.0)


def _logged_text(plan: Plan, ex: Exercise, groups, all_top: bool, raised: float | None) -> str:
    working, _reps = _working(groups)
    if ex.unit == "min":
        return f"Logged: {ex.name}." + (" That's the top of the range: a little faster or steeper next time." if all_top else "")
    if ex.unit == "band":
        return f"Logged: {ex.name}. " + ("Every set at the top of the range: a stronger band or slower next time." if all_top else f"Stay with it until every set reaches {ex.high}.")
    if ex.unit == "bw":
        added = (lambda w: f"body weight + {w:g} {plan.mass}")
        if raised is not None:
            text = f"Logged: {ex.name}. Every set at the top of the range: next time {added(raised)}."
        elif all_top and not working:
            text = f"Logged: {ex.name}. Every set at the top of the range: make it harder next time ({plan.harder_bw})."
        elif working:
            text = f"Logged: {ex.name} at {added(working)}. Stay at this weight until every set reaches {ex.high}."
        else:
            text = f"Logged: {ex.name}. Stay {'at this weight' if ex.step else 'with it'} until every set reaches {ex.high}."
    else:
        unit = {"kg/hand": " per hand", "plates": " plates", "lb": " lb", "lb/hand": " lb per hand"}.get(ex.unit, " kg")
        if raised is not None:
            text = f"Logged: {ex.name}. Every set at the top of the range: next time {raised:g}{unit}."
        elif all_top:                                       # D172: no heavier weight at home (step 0)
            text = f"Logged: {ex.name}. Every set at the top of the range: make it harder next time ({plan.harder_bw})."
        else:
            text = f"Logged: {ex.name}. Stay at this weight until every set reaches {ex.high}."
    if len(groups) > 1:
        text += f" The sets at {working or 0:g} count; the lighter ones are kept as warm-up or back-off sets."
    return text
