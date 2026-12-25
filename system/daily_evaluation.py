"""
system/daily_evaluation.py

The daily evaluation tick (v0.39, section 11.9). In the first periodic cycle after local midnight (APP_TIMEZONE) the
previous local day is evaluated exactly once:

  1. facts of the day: goals assigned / met, check-ins due / ok, confirmed violations;
  2. Token Progress Pool: add P_daily; every full 1.0 earns one token (`token_pool.earned`) in the append-only ledger;
  3. Clean Day streak: a clean day extends the streak and records `CLEAN_STREAK_BONUS` Trust evidence; a dirty day
     resets the streak (a violation, failed goal or missed check-in therefore always ends the run).

Everything for one date happens in ONE transaction and is keyed by (user, date): a re-run, a restart or two instances
change nothing twice. Missed days (the process was down) are caught up, at most 7 and oldest first; the very first
run evaluates only yesterday.

Owner, 2026-11-13 (before, the pool filled on bad days and one incident spoiled days it should not):
- A day without an assigned goal uses the share of check-ins answered as its goal ratio (1.0 only when nothing was due either), and a day
  with a confirmed incident in any domain adds nothing to the pool.
- Owner, 2026-11-15: a training session verified in Chaster adds TRAINING_BONUS["full"] (0.15) or ["short"] (0.08) to the pool on an
  earning day, and on a day with goals it also counts as one more goal met.
- `violations` (clean day, probation) counts only incidents of this evaluation's own Trust domain, and never the repeated-missed-check-ins
  incident: it is created the morning after, and its misses already spoiled their own day.

Goal definition of a day: a goal is "assigned" for date d when its progress period ended on
d (the latest evidence of the goal counts) or it was marked COMPLETED on d (met). A day without any such goal has a goal
ratio of 1.0.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from release_engine.service import ReleaseEngine
from release_engine.token_pool import TOKEN_SOURCE, apply_day
from release_engine.token_workouts import CLEAN_FACTOR, LONGEST_WAIT, DayWorkouts, drop_day_in_transaction, paid_on_in_transaction
from schedule_windows.windows import WindowConfig
from trust_manager.clean_streak import advance, is_clean_day
from trust_manager.repository import TrustManager

logger = logging.getLogger("ai_coach_keyholder.system.daily_evaluation")

__all__ = ["DailyEvaluationTask", "DayFacts", "MAX_CATCH_UP_DAYS", "get_daily_evaluations"]

MAX_CATCH_UP_DAYS = 7
TRAINING_BONUS = {"full": Decimal("0.15"), "short": Decimal("0.08")}     # owner, 2026-11-15
WEEK_BONUS = Decimal("0.10")            # owner, 2026-11-15: every planned session of the week verified (paid on Sunday)
RAISE_BONUS = Decimal("0.05")           # owner, 2026-11-15: each weight increase earned through `log`
RAISE_BONUS_MAX = Decimal("0.10")       # a day's cap for raises
# Owner, 2026-12-02 ("Clean-week bonus"): every 7th day in a row without a confirmed incident (any domain) adds this, and it repeats each
# clean week. Runs count from CLEAN_WEEK_FROM at the earliest (nothing before the decision pays).
CLEAN_WEEK_BONUS = Decimal("0.30")
# D251 (owner, 2026-12-20, idea 8; replay: "5, 10 and 20 days", a day counts only if its planned full training was done or came off for
# plans, health or an exemption): progress toward a token at each milestone of that streak, then every further 10 days.
MILESTONES = {5: Decimal("0.25"), 10: Decimal("0.5"), 20: Decimal("1.0")}
MILESTONE_EVERY, MILESTONE_LATER = 10, Decimal("0.5")


def milestone_reward(streak: int) -> Decimal:
    """D251: the pool progress a training-clean streak of `streak` days pays on the day it is reached (0 on other days)."""
    if streak in MILESTONES:
        return MILESTONES[streak]
    return MILESTONE_LATER if streak > max(MILESTONES) and streak % MILESTONE_EVERY == 0 else Decimal(0)
CLEAN_WEEK_FROM = date(2026, 12, 2)
# Owner, 2026-12-02 ("With the bedtime we could do how good the sleep was"; then his Apple Watch "Sleep Score"): the night that ended on the
# day, scored like Apple's (health_data.sleep_score: duration 50, bedtime 30, interruptions 20). "High" (85+) adds GOOD_SLEEP_BONUS, "OK" (70+)
# half of it, lower (or no data) nothing.
HIGH_SLEEP_SCORE, OK_SLEEP_SCORE = 85, 70
GOOD_SLEEP_BONUS = Decimal("0.08")
_CHECK_IN_CONCLUDED = ("answered", "answered_uncertain", "insufficient", "missed")
# Its misses already spoil their own day; the incident itself is created the next morning (owner, 2026-11-13: no double count).
_NOT_A_DAY_VIOLATION = frozenset({"CHECKIN_REPEATED_NONCOMPLIANCE"})


@dataclass(frozen=True)
class DayFacts:
    goals_assigned: int
    goals_met: int
    check_ins_due: int
    check_ins_ok: int
    violations: int
    any_violations: int = 0     # confirmed incidents of the day in ANY domain (still without the repeated-misses one): no pool progress
    training_full: int = 0      # training sessions verified in Chaster that day (owner, 2026-11-15)
    training_short: int = 0
    week_complete: bool = False   # Sunday: every planned session of the week verified (health-cancelled or slotless ones excused)
    raises: int = 0               # weight increases earned through `log` that day
    surprise: Decimal = Decimal(0)   # research a (owner, 2026-11-15): surprise rewards of tasks verified that day
    cost: Decimal = Decimal(0)    # B7 (owner, 2026-11-16): accepted temptations that day, taken off the pool (never below 0)
    board: Decimal = Decimal(0)   # P1 (owner, 2026-11-15): rewards of task-board tasks verified that day
    edge: Decimal = Decimal(0)    # owner, 2026-11-28: edging during a release session that day (+0.05, the bot ran the toy)
    clean_week: bool = False      # owner, 2026-12-02: this day completes 7 (14, 21 ...) days in a row without an incident
    sleep: Decimal = Decimal(0)   # owner, 2026-12-02: the night's sleep bonus
    learning: Decimal = Decimal(0)   # D148 (owner, 2026-12-08): +0.05 for a counted Duolingo streak day; earned, never scaled
    # D140 (owner, 2026-12-07: "Scale by caged hours, but not the part of the tokens that I deserved (like workout). Only scale the ones like
    # tokens for a clean day etc."): the share of the day he was locked, by the exemptions that opened the lock (never health). It scales the
    # clean-day progress and the clean-week bonus; training, the week bonus, raises, the board, surprises, edging and sleep are his in full.
    caged: Decimal = Decimal(1)

    @property
    def training_bonus(self) -> Decimal:
        return (TRAINING_BONUS["full"] * self.training_full + TRAINING_BONUS["short"] * self.training_short
                + (WEEK_BONUS if self.week_complete else Decimal(0)) + min(RAISE_BONUS * self.raises, RAISE_BONUS_MAX) + self.board + self.surprise + self.edge
                + (CLEAN_WEEK_BONUS * self.caged if self.clean_week else Decimal(0)) + self.sleep + self.learning)


def get_daily_evaluations(core: CoreDatabase, user_id: str, start: date, end: date) -> list[dict]:
    """Roadmap slice 5 (weekly review): the stored evaluations of `start`..`end` (local dates, inclusive), oldest first. Read-only."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT local_date, check_ins_due, check_ins_ok, tokens_earned, progress, paused, clean FROM daily_evaluations "
                            "WHERE user_id = ? AND local_date BETWEEN ? AND ? ORDER BY local_date", (user_id, start.isoformat(), end.isoformat()))
    return [dict(r) for r in rows]


class DailyEvaluationTask:
    workouts = None                         # D273: see __init__

    def __init__(
        self, db_path: str | Path, *, core: CoreDatabase | None = None, window_config: WindowConfig, user_id: str,
        trust_domain: str, engine: ReleaseEngine, trust: TrustManager, conditioning=None, paused_between=None,
    ) -> None:
        """`conditioning` (release_engine.conditioning.ProgressiveConditioning, Phase F4, only while ENABLE_SLAVE_TRAINING is on) sets the pool's
        payout threshold to base(mode) * factor; without it the threshold is 1.0. `paused_between(start, end)` (Phase G6, iron_contract.vacation) is true
        for a local day that lies entirely inside a vacation: such a day is recorded as paused and changes neither the pool, nor the streak, nor tokens."""
        self.db_path = Path(db_path)
        self._core = core if core is not None else CoreDatabase(self.db_path)
        self._cfg = window_config
        self._user = user_id
        self._domain = trust_domain
        self._engine = engine
        self._trust = trust
        self._conditioning = conditioning
        self._paused_between = paused_between
        # Owner, 2026-11-29: (local date) -> bool, a task came off that day for "I have plans". Set by the wiring (obedience).
        self.plans_on = None
        self.resting_on = None                 # D290: `(start, end) -> bool`, a health break ran that day: the training streak stands still
        # Owner, 2026-12-06 ("Yes, build it"): after a day that pushed back the token that pays for the release, a DM with the old and new day
        # (system/release_token_forecast.py). His install only; set by the wiring.
        self.release_forecast = False
        # Owner, 2026-12-06 ("I will always eventually get released even if I missed all the workouts, but it will take significantly
        # longer"; chose "1 clean day"): an unexplained missed full workout also takes one clean day's progress off the pool. His install only.
        self.training_miss_cost = False
        # D157 (live, 2026-12-10): the day before the first invited wearer joined was evaluated as a clean, fully caged day (pool, streak and
        # Trust). An additional wearer's first day is the one they accepted on; None: no bound (the owner). Set by the wiring.
        self.first_day: date | None = None
        # D251 (owner, 2026-12-20, idea 8): the training-clean streak and its milestones. His install only; set by the wiring.
        self.training_milestones = False
        # D273 (owner, 2026-12-22): release_engine.token_workouts.TokenWorkouts, a full upper-body and a full leg workout per token. His install only;
        # set by the wiring, in force from the relock after his next release.
        self.workouts = None

    def _rate(self, tx: Transaction, day: date, trust: Decimal) -> Decimal:
        """What a clean day adds, for the forecasts (D273: under the workout rule only its own days say so)."""
        from system.release_token_forecast import clean_rate_in_transaction
        row = tx.fetch_one("SELECT started_at FROM token_workout_rule WHERE user_id = ? AND started_at IS NOT NULL", (self._user,)) if self.workouts else None
        if row is None:
            return clean_rate_in_transaction(tx, self._user, day, trust)
        from infrastructure.time_format import parse_iso
        return clean_rate_in_transaction(tx, self._user, day, trust, since=self._cfg.local(parse_iso(row["started_at"])).date(), factor=CLEAN_FACTOR)

    def get_token_waits_for(self, now: datetime) -> str | None:
        """Read-only (D273): the workouts the next token still needs, in words; None when none or the rule is not in force."""
        return self.workouts.waits_for(now) if self.workouts is not None else None

    def _waited_long(self, tx: Transaction, day: date, threshold: Decimal) -> bool:
        """D273: the points have been enough for a token for LONGEST_WAIT days, and none came."""
        first = (day - timedelta(days=LONGEST_WAIT)).isoformat()
        rows = tx.fetch_all("SELECT pool_after, tokens_earned FROM daily_evaluations WHERE user_id = ? AND local_date >= ? AND local_date < ?",
                            (self._user, first, day.isoformat()))
        before = tx.fetch_one("SELECT 1 FROM daily_evaluations WHERE user_id = ? AND local_date <= ?", (self._user, first))
        return before is not None and all(Decimal(str(r["pool_after"])) >= threshold and not int(r["tokens_earned"] or 0) for r in rows)

    def _training_ok(self, day: date) -> bool:
        """D251: the day's planned full session was verified, or came off (plans, health, an exemption); a day without one is fine too.
        Short sessions are optional and never count against it."""
        from obedience.service import get_training_outcomes
        got = get_training_outcomes(self._core, self._user, day.isoformat(), day.isoformat()).get(day.isoformat())
        if got is None or str(got["catalog_key"]).startswith("training:short:"):
            return True
        return got["status"] in ("passed", "cancelled")

    def run(self, now: datetime) -> list[str]:
        """Evaluates every finished local day that has not been evaluated yet; returns the dates done."""
        done: list[str] = []
        try:
            self._look_again(now)
        except Exception:
            logger.exception("An evaluated day could not be looked at again; it stays as it was.")
        if self.workouts is not None:
            try:
                self.workouts.arm(now)
                self.workouts.start_if_relocked(now)
            except Exception:
                logger.exception("Whether he relocked after his release could not be read; the token rule waits.")
        for day in self._pending_days(now):
            if self._evaluate(day, now):
                done.append(day.isoformat())
        return done

    # ------------------------------------------------------------------ internals

    def _pending_days(self, now: datetime) -> list[date]:
        today = self._cfg.local(now).date()
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT MAX(local_date) AS d FROM daily_evaluations WHERE user_id = ?", (self._user,))
        first = today - timedelta(days=1) if row["d"] is None else date.fromisoformat(row["d"]) + timedelta(days=1)
        first = max(first, today - timedelta(days=MAX_CATCH_UP_DAYS), self.first_day or date.min)
        return [first + timedelta(days=i) for i in range((today - first).days)]

    def _bounds(self, day: date) -> tuple[datetime, datetime]:
        return self._cfg.to_utc(day, time(0, 0)), self._cfg.to_utc(day + timedelta(days=1), time(0, 0))

    def _facts(self, day: date) -> DayFacts:
        start, end = self._bounds(day)
        lo, hi = _iso(start), _iso(end)
        with self._core.transaction() as tx:
            evidence = tx.fetch_all(
                "SELECT goal_group_id, outcome FROM goal_evidence WHERE period_end >= ? AND period_end < ? "
                "ORDER BY created_at, rowid", (lo, hi))
            completed = tx.fetch_all(
                "SELECT goal_group_id FROM goals WHERE status = 'completed' AND status_changed_at >= ? AND status_changed_at < ?",
                (lo, hi))
            marks = ",".join("?" for _ in _CHECK_IN_CONCLUDED)
            check_ins = tx.fetch_all(
                f"SELECT status FROM check_ins WHERE user_id = ? AND local_date = ? AND status IN ({marks})",
                (self._user, day.isoformat(), *_CHECK_IN_CONCLUDED))
        outcome: dict[str, bool] = {}
        for r in evidence:                                  # the latest evidence of a goal decides
            outcome[r["goal_group_id"]] = r["outcome"] == "met"
        for r in completed:
            outcome[r["goal_group_id"]] = True
        from obedience.service import get_verified_training
        training = get_verified_training(self._core, self._user, day.isoformat())
        short = sum(1 for k in training if k.startswith("training:short:"))
        if outcome:                                         # a day with goals: each verified session is one more kept item
            for k in training:
                outcome[f"training:{k}"] = True
        day_incidents = [c for c in self._trust.get_confirmed_incidents_since(start)
                         if c.created_at < end and c.rule_group_id not in _NOT_A_DAY_VIOLATION]
        return DayFacts(
            goals_assigned=len(outcome), goals_met=sum(outcome.values()), check_ins_due=len(check_ins),
            check_ins_ok=sum(1 for c in check_ins if c["status"] in ("answered", "answered_uncertain")),
            violations=sum(1 for c in day_incidents if c.trust_domain == self._domain), any_violations=len(day_incidents),
            training_full=len(training) - short, training_short=short,
            week_complete=self._week_complete(day), raises=self._raises(lo, hi) if training or self._trained_before(day) else 0,
            # raises only with a verified session that day, or the day before (bug fix 2026-11-16: sets are often logged the next day)
            board=self._board(lo, hi), surprise=self._surprise(lo, hi), cost=self._cost(lo, hi) + self._training_forfeits(day, lo, hi),
            edge=self._edge(lo, hi),
            clean_week=not day_incidents and self._clean_week(day, end), sleep=self._sleep(day), caged=self._caged(lo, hi, start, end),
            learning=self._learning(day),
        )

    def _caged(self, lo: str, hi: str, start: datetime, end: datetime) -> Decimal:
        """D140: 1 minus the share of the local day the lock was open for an exemption (overlaps counted once); 1 when unreadable."""
        try:
            from exemptions.service import get_uncaged_spans
            from infrastructure.time_format import parse_iso
            spans = sorted((parse_iso(a), parse_iso(b)) for a, b in get_uncaged_spans(self._core, self._user, lo, hi))
        except Exception:
            logger.exception("Exemption times could not be read; the day counts in full.")
            return Decimal(1)
        out, reach = timedelta(0), start
        for a, b in spans:
            a = max(a, reach)
            if b > a:
                out += b - a
                reach = b
        share = Decimal(1) - Decimal(str(out.total_seconds())) / Decimal(str((end - start).total_seconds()))
        return min(Decimal(1), max(Decimal(0), share)).quantize(Decimal("0.0001"))

    def _learning(self, day: date) -> Decimal:
        try:
            from learning.duolingo import DUOLINGO_BONUS, get_duolingo_done
            return DUOLINGO_BONUS if get_duolingo_done(self._core, self._user, day.isoformat()) else Decimal(0)
        except Exception:
            logger.exception("Duolingo could not be read; the day counts without it.")
            return Decimal(0)

    def _sleep(self, day: date) -> Decimal:
        try:
            from health_data.service import get_sleep_score
            score = get_sleep_score(self._core, self._user, day.isoformat(), self._cfg.local)
        except Exception:
            logger.exception("Sleep could not be read; the day counts without it.")
            return Decimal(0)
        if score is None:
            return Decimal(0)
        return GOOD_SLEEP_BONUS if score >= HIGH_SLEEP_SCORE else (GOOD_SLEEP_BONUS / 2 if score >= OK_SLEEP_SCORE else Decimal(0))

    def _clean_week(self, day: date, end: datetime) -> bool:
        """Owner, 2026-12-02: `day` is the 7th, 14th, ... day of a run without a confirmed incident (any domain; the repeated-misses one aside,
        as for the day itself). The run starts the day after the latest incident, and never before CLEAN_WEEK_FROM."""
        if day < CLEAN_WEEK_FROM:
            return False
        start = self._cfg.to_utc(CLEAN_WEEK_FROM, time(0, 0))
        last = max((self._cfg.local(c.created_at).date() for c in self._trust.get_confirmed_incidents_since(start)
                    if c.created_at < end and c.rule_group_id not in _NOT_A_DAY_VIOLATION), default=None)
        run_start = CLEAN_WEEK_FROM if last is None else max(CLEAN_WEEK_FROM, last + timedelta(days=1))
        length = (day - run_start).days + 1
        return length > 0 and length % 7 == 0

    def _edge(self, lo: str, hi: str) -> Decimal:
        try:
            from temptations.service import get_release_edge_rewards
            return get_release_edge_rewards(self._core, self._user, lo, hi)
        except Exception:
            logger.exception("Release edging rewards could not be read; the day counts without them.")
            return Decimal(0)

    def _cost(self, lo: str, hi: str) -> Decimal:
        try:
            from temptations.service import get_temptation_costs
            cost = get_temptation_costs(self._core, self._user, lo, hi)
        except Exception:
            logger.exception("Temptation costs could not be read; the day counts without them.")
            cost = Decimal(0)
        return cost + self._board_forfeits(lo, hi)

    def _board_forfeits(self, lo: str, hi: str) -> Decimal:
        """Owner, 2026-11-30 ("Lose the reward's worth"): a taken board task missed or failed without an explanation takes its reward off the
        pool on the day it came to count (never below 0). A withdrawn incident forfeits nothing."""
        try:
            from infractions.signals import SignalKind, get_confirmed_subjects
            from task_board.service import get_board_forfeits
            from trust_manager.repository import get_withdrawn_incidents
            counted = get_confirmed_subjects(self._core, self._user, lo, hi, kind=SignalKind.OBEDIENCE_MISSED)
            withdrawn = get_withdrawn_incidents(self._core, [i for _s, i in counted])
            return get_board_forfeits(self._core, self._user, [s for s, i in counted if i not in withdrawn])
        except Exception:
            logger.exception("Board forfeits could not be read; the day counts without them.")
            return Decimal(0)

    def _training_forfeits(self, day: date, lo: str, hi: str) -> Decimal:
        """Owner, 2026-12-06 ("1 clean day"): each full training session missed without an explanation (its finding confirmed that day, not
        withdrawn) takes one clean day's progress off the pool, on top of the day earning nothing. Optional short sessions never cost."""
        if not self.training_miss_cost:
            return Decimal(0)
        try:
            from infractions.signals import SignalKind, get_confirmed_subjects
            from obedience.service import get_task_keys
            from trust_manager.repository import get_withdrawn_incidents
            counted = get_confirmed_subjects(self._core, self._user, lo, hi, kind=SignalKind.OBEDIENCE_MISSED)
            withdrawn = get_withdrawn_incidents(self._core, [i for _s, i in counted])
            ids = [s for s, i in counted if i not in withdrawn]
            keys = get_task_keys(self._core, self._user, ids)
            missed = sum(1 for s in ids if keys.get(s, "").startswith("training:") and not keys[s].startswith("training:short:"))
            if not missed:
                return Decimal(0)
            state = self._trust.get_domain_state(self._domain)
            trust = Decimal(str(min(1.0, max(0.0, state.score)))) if state is not None else Decimal(1)
            with self._core.transaction() as tx:
                value = self._rate(tx, day - timedelta(days=1), trust)
            return (value * missed).quantize(Decimal("0.000001"))
        except Exception:
            logger.exception("Missed-workout costs could not be read; the day counts without them.")
            return Decimal(0)

    def _surprise(self, lo: str, hi: str) -> Decimal:
        try:
            from obedience.service import get_surprise_rewards
            from protocol.service import get_draw_rewards                                                  # D299: the monthly draw
            return get_surprise_rewards(self._core, self._user, lo, hi) + get_draw_rewards(self._core, self._user, lo, hi)
        except Exception:
            logger.exception("Surprise rewards could not be read; the day counts without them.")
            return Decimal(0)

    def _board(self, lo: str, hi: str) -> Decimal:
        try:
            from task_board.service import get_board_rewards
            return get_board_rewards(self._core, self._user, lo, hi)
        except Exception:
            logger.exception("Board rewards could not be read; the day counts without them.")
            return Decimal(0)

    def _week_complete(self, day: date) -> bool:
        """On a Sunday: every session the plan gave Monday..Sunday was verified; one cancelled (health or an exemption) or skipped for lack of
        a free slot is excused (never counts against him); at least two must remain."""
        if day.weekday() != 6:
            return False
        from obedience.service import get_training_outcomes
        from training.service import get_planned_sessions
        monday = (day - timedelta(days=6)).isoformat()
        planned = get_planned_sessions(self._core, self._user, monday, day.isoformat())
        outcomes = get_training_outcomes(self._core, self._user, monday, day.isoformat())
        counted, shorts_owed, short_done = 0, False, False
        for local_date, key in planned.items():
            o = outcomes.get(local_date)
            if o is not None and (o["status"] == "cancelled" or (o["status"] == "skipped" and o["outcome"] == "no_free_slot")):
                continue
            verified = o is not None and (o["status"], o["outcome"]) == ("passed", "verified")
            if key.endswith("_short"):
                # D135 (owner, 2026-12-06, "Full + one short"): of the optional short sessions, one verified is enough. With one short
                # session a week (other plans) that is the same rule as before.
                shorts_owed, short_done = True, short_done or verified
                continue
            if not verified:
                return False
            counted += 1
        if shorts_owed and not short_done:
            return False
        return counted + short_done >= 2

    def _trained_before(self, day: date) -> bool:
        from obedience.service import get_verified_training
        return bool(get_verified_training(self._core, self._user, (day - timedelta(days=1)).isoformat()))

    def _raises(self, lo: str, hi: str) -> int:
        from training.service import get_raises
        return get_raises(self._core, self._user, lo, hi)

    def get_expected_release_token_day(self) -> date | None:
        """Read-only (D181, owner 2026-12-11: yes to "tell you that expected day whenever you ask"): the day whose evaluation brings the token that pays for
        the release, if every day from now on is clean. None: one is ready, nothing is evaluated yet, or this install doesn't tell (`release_forecast`)."""
        if not self.release_forecast:
            return None
        from release_engine.ledger import balance
        from system.release_token_forecast import expected_day
        state = self._trust.get_domain_state(self._domain)
        if state is None:
            return None
        score = Decimal(str(min(1.0, max(0.0, state.score))))
        with self._core.transaction() as tx:
            last = tx.fetch_one("SELECT MAX(local_date) AS d FROM daily_evaluations WHERE user_id = ?", (self._user,))["d"]
            pool = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (self._user,))
            if last is None or pool is None:
                return None
            threshold = self._conditioning.threshold_in(tx, self._user) if self._conditioning is not None else 1
            rate = self._rate(tx, date.fromisoformat(last), score)
            return expected_day(date.fromisoformat(last) + timedelta(days=1), Decimal(pool["pool"]), balance(tx, self._user), Decimal(str(threshold)), rate)

    def get_token_day_if_missed(self, *, training: bool) -> tuple[date | None, date | None]:
        """Live, 2026-12-21: "How does the release date move if I skip today's workout?" went to the model, which would not say. (the day now,
        the day if the coming day earns nothing and, for a full workout missed without an explanation, also loses one clean day's progress).
        Read-only; (None, None) when this install doesn't tell or nothing is evaluated yet."""
        if not self.release_forecast:
            return None, None
        from release_engine.ledger import balance
        from system.release_token_forecast import expected_day
        state = self._trust.get_domain_state(self._domain)
        if state is None:
            return None, None
        score = Decimal(str(min(1.0, max(0.0, state.score))))
        with self._core.transaction() as tx:
            last = tx.fetch_one("SELECT MAX(local_date) AS d FROM daily_evaluations WHERE user_id = ?", (self._user,))["d"]
            pool = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (self._user,))
            if last is None or pool is None:
                return None, None
            threshold = Decimal(str(self._conditioning.threshold_in(tx, self._user) if self._conditioning is not None else 1))
            rate = self._rate(tx, date.fromisoformat(last), score)
            have, start = balance(tx, self._user), date.fromisoformat(last) + timedelta(days=1)
            now_day = expected_day(start, Decimal(pool["pool"]), have, threshold, rate)
            cost = rate if training and self.training_miss_cost else Decimal(0)
            return now_day, expected_day(start + timedelta(days=1), Decimal(pool["pool"]) - cost, have, threshold, rate)

    def _evaluate(self, day: date, now: datetime) -> bool:
        state = self._trust.get_domain_state(self._domain)
        if state is None:
            logger.warning("Daily evaluation skipped: the Trust domain is not available.")
            return False
        score = Decimal(str(min(1.0, max(0.0, state.score))))
        facts = self._facts(day)
        counted = self.workouts.for_day(day, week_complete=facts.week_complete) if self.workouts is not None and self.workouts.in_force(day) else None
        if self._paused_between is not None and self._paused_between(*self._bounds(day)):
            self._log_facts(day, facts, "paused (vacation or no lock)")
            return self._record_paused(day, facts, score, now, counted)
        # Owner, 2026-11-29 ("Streak kept, no token"): a day whose task came off for his plans is a paused day, unless something else went
        # wrong that day (a violation is never hidden by a date).
        if (self.plans_on is not None and self._plans_day(day)
                and is_clean_day(violations=facts.violations, goals_assigned=facts.goals_assigned, goals_met=facts.goals_met,
                                 check_ins_due=facts.check_ins_due, check_ins_ok=facts.check_ins_ok)):
            self._log_facts(day, facts, "paused (plans)")
            return self._record_paused(day, facts, score, now, counted)
        clean = is_clean_day(
            violations=facts.violations, goals_assigned=facts.goals_assigned, goals_met=facts.goals_met,
            check_ins_due=facts.check_ins_due, check_ins_ok=facts.check_ins_ok,
        )
        self._log_facts(day, facts, "clean" if clean else "not clean")
        try:
            trained = self._training_ok(day) if self.training_milestones and not (self.resting_on and self.resting_on(*self._bounds(day))) else None
        except Exception:
            logger.exception("The day's training could not be read; the training streak is left as it was.")
            trained = None

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM daily_evaluations WHERE user_id = ? AND local_date = ?", (self._user, day.isoformat())):
                return False
            pool_row = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (self._user,))
            streak_row = tx.fetch_one("SELECT streak FROM clean_streak_state WHERE user_id = ?", (self._user,))
            pool_before = Decimal(pool_row["pool"]) if pool_row else Decimal(0)
            streak_before = int(streak_row["streak"]) if streak_row else 0

            threshold = self._conditioning.threshold_in(tx, self._user) if self._conditioning is not None else 1
            done, total = ((facts.goals_met, facts.goals_assigned) if facts.goals_assigned
                           else (facts.check_ins_ok, facts.check_ins_due))
            t_streak, reward = None, Decimal(0)
            if trained is not None:                              # D251
                prev = tx.fetch_one("SELECT training_streak_after FROM daily_evaluations WHERE user_id = ? AND training_streak_after IS NOT NULL "
                                    "ORDER BY local_date DESC LIMIT 1", (self._user,))
                t_streak = (int(prev["training_streak_after"]) if prev else 0) + 1 if clean and trained and facts.any_violations == 0 else 0
                reward = milestone_reward(t_streak)
            if counted is None:
                result = apply_day(pool_before, done, total, score, threshold, earning=facts.any_violations == 0, bonus=facts.training_bonus + reward,
                                   cost=facts.cost, scale=facts.caged)
            else:                                                # D273: workout points always count; a token needs its pair
                pays = counted.waits_for is None or self._waited_long(tx, day, Decimal(str(threshold)))
                rest = replace(facts, training_full=0, training_short=0, week_complete=False)
                result = apply_day(pool_before + counted.points, done, total, score, threshold, earning=facts.any_violations == 0,
                                   bonus=rest.training_bonus + reward, cost=facts.cost, scale=facts.caged * CLEAN_FACTOR, pay=int(pays))
                result = replace(result, progress=result.progress + counted.points)
                self.workouts.record_in_transaction(tx, day, counted, token=result.tokens_earned > 0)
            if facts.caged < 1 and facts.any_violations == 0:
                decision("daily_evaluation", "The clean-day progress was scaled by the hours locked (an exemption opened the lock).",
                         local_date=day.isoformat(), locked_share=str(facts.caged))
            if result.tokens_earned:
                self._engine._earn_in_transaction(
                    tx, user_id=self._user, amount=result.tokens_earned, reason_code=TOKEN_SOURCE,
                    source_event_id=f"token_pool:{self._user}:{day.isoformat()}", now=now)
            step = advance(streak_before, score, clean=clean)
            if step.delta > 0:
                self._trust._record_clean_streak_bonus_in_transaction(
                    tx, user_id=self._user, local_date=day.isoformat(), trust_domain=self._domain,
                    bonus=float(step.delta), streak=step.streak, now=now)

            tx.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(user_id) DO UPDATE SET pool = excluded.pool, updated_at = excluded.updated_at",
                       (self._user, str(result.pool_after), _iso(now)))
            tx.execute("INSERT INTO clean_streak_state (user_id, streak, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(user_id) DO UPDATE SET streak = excluded.streak, updated_at = excluded.updated_at",
                       (self._user, step.streak, _iso(now)))
            tx.execute(
                "INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, "
                "violations, trust_used, progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self._user, day.isoformat(), facts.goals_assigned, facts.goals_met, facts.check_ins_due, facts.check_ins_ok,
                 facts.violations, str(score), str(result.progress), str(result.pool_after), result.tokens_earned,
                 int(clean), step.streak, str(step.delta), _iso(now)))
            if t_streak is not None:
                tx.execute("UPDATE daily_evaluations SET training_streak_after = ?, milestone_bonus = ? WHERE user_id = ? AND local_date = ?",
                           (t_streak, str(reward) if reward else None, self._user, day.isoformat()))
                if reward:
                    decision("daily_evaluation", "A training-clean milestone was reached.", local_date=day.isoformat(), days=t_streak)
            self._earn_back_in_transaction(tx, now)
            if self.release_forecast:
                from release_engine.ledger import balance
                from system.release_token_forecast import notify_if_moved_in_transaction
                waits = counted.waits_for if counted is not None and not result.tokens_earned else None
                notify_if_moved_in_transaction(
                    tx, user_id=self._user, day=day, now=now, pool_before=pool_before, pool_after=Decimal(result.pool_after),
                    balance_after=balance(tx, self._user), tokens_earned=result.tokens_earned, threshold=Decimal(str(threshold)), trust=score,
                    violations=facts.any_violations, check_ins_due=facts.check_ins_due, check_ins_ok=facts.check_ins_ok, cost=Decimal(str(facts.cost)),
                    rate=self._rate(tx, day - timedelta(days=1), score), waits_for=waits)
            write_event(tx, DomainEvent(
                event_type="daily_evaluation.completed", source_module="system",
                payload={"local_date": day.isoformat(), "tokens_earned": result.tokens_earned, "clean": clean,
                         "streak": step.streak, "trust_domain": self._domain, "check_ins_due": facts.check_ins_due,
                         "check_ins_ok": facts.check_ins_ok,
                         **({"token_waits_for": counted.waits_for} if counted is not None and result.pool_after >= Decimal(str(threshold)) and counted.waits_for
                            and not result.tokens_earned else {}),
                         **({"training_streak": t_streak, "milestone_bonus": str(reward) if reward else None} if t_streak is not None else {})},
                occurred_at=now))
            return True

        return bool(apply_transition(self._core, write=write))

    @staticmethod
    def _log_facts(day: date, facts: DayFacts, outcome: str) -> None:
        """D155: what the day counted for, so a question like "where is my bonus?" is answered from the log. No Trust, no pool, no tokens."""
        counted = {k: (str(v) if isinstance(v, Decimal) else v) for k, v in vars(facts).items() if v or k == "caged"}
        decision("daily_evaluation", f"The day was evaluated: {outcome}.", local_date=day.isoformat(), counted=counted)

    def _plans_day(self, day: date) -> bool:
        try:
            return bool(self.plans_on(day))
        except Exception:
            logger.exception("Whether a day had plans could not be read; it is evaluated as usual.")
            return False

    def _look_again(self, now: datetime) -> bool:
        """D187 (owner, 2026-12-12): the newest evaluated day is evaluated again when it was not clean only because of a check-in that has since been excused
        (supervision.excuse_missed_check_in). Only when it earned no token, was not paused, nothing changed the pool or the streak since, and the day is clean
        now. The old numbers stay in the event. True when it was evaluated again."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM daily_evaluations WHERE user_id = ? ORDER BY local_date DESC LIMIT 1", (self._user,))
        if row is None or row["clean"] or row["paused"] or int(row["tokens_earned"] or 0):
            return False
        with self._core.transaction() as tx:                     # cheap gate first: a check-in of that day excused after it was evaluated
            if tx.fetch_one("SELECT 1 FROM check_ins WHERE user_id = ? AND local_date = ? AND status = 'skipped' AND updated_at > ?",
                            (self._user, row["local_date"], row["created_at"])) is None:
                return False
        day = date.fromisoformat(row["local_date"])
        facts = self._facts(day)
        if (facts.check_ins_due, facts.check_ins_ok) == (row["check_ins_due"], row["check_ins_ok"]) or not is_clean_day(
                violations=facts.violations, goals_assigned=facts.goals_assigned, goals_met=facts.goals_met,
                check_ins_due=facts.check_ins_due, check_ins_ok=facts.check_ins_ok):
            return False

        def undo(tx: Transaction, _s: object) -> bool:
            pool = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (self._user,))
            streak = tx.fetch_one("SELECT streak FROM clean_streak_state WHERE user_id = ?", (self._user,))
            if pool is None or Decimal(pool["pool"]) != Decimal(row["pool_after"]) or (streak is not None and int(streak["streak"]) != int(row["streak_after"])):
                return False                                     # something changed them since: left alone
            before = tx.fetch_one("SELECT pool_after, streak_after FROM daily_evaluations WHERE user_id = ? AND local_date < ? ORDER BY local_date DESC LIMIT 1",
                                  (self._user, row["local_date"]))
            tx.execute("UPDATE token_pool_state SET pool = ?, updated_at = ? WHERE user_id = ?", (before["pool_after"] if before else "0", _iso(now), self._user))
            tx.execute("INSERT INTO clean_streak_state (user_id, streak, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(user_id) DO UPDATE SET streak = excluded.streak, updated_at = excluded.updated_at",
                       (self._user, int(before["streak_after"]) if before else 0, _iso(now)))
            drop_day_in_transaction(tx, self._user, row["local_date"])
            tx.execute("DELETE FROM daily_evaluations WHERE user_id = ? AND local_date = ?", (self._user, row["local_date"]))
            write_event(tx, DomainEvent(event_type="daily_evaluation.looked_again", source_module="system", occurred_at=now,
                                        payload={"local_date": row["local_date"], "was": {k: row[k] for k in ("check_ins_due", "check_ins_ok", "progress", "pool_after",
                                                                                                             "clean", "streak_after", "bonus")}}))
            return True

        if not apply_transition(self._core, write=undo):
            return False
        decision("daily_evaluation", "A day is evaluated again: a missed check-in of it was excused.", local_date=row["local_date"])
        return self._evaluate(day, now)

    def is_spoiled(self, day: date) -> bool:
        """D268: what is already concluded of `day` keeps it from being clean, and so from being a paused day for plans."""
        f = self._facts(day)
        return not is_clean_day(violations=f.violations, goals_assigned=f.goals_assigned, goals_met=f.goals_met, check_ins_due=f.check_ins_due,
                                check_ins_ok=f.check_ins_ok)

    def correct_as_paused(self, days: list[date], *, reason: str, now: datetime) -> list[str]:
        return correct_days_as_paused(self._core, self._user, days, reason=reason, now=now)

    def _earn_back_in_transaction(self, tx: Transaction, now: datetime) -> None:
        """D197 (owner, 2026-12-13): one token of a slip that cost two comes back after seven clean days without another slip, with a notice.
        Inside the day's own transaction, so it is decided once with the day."""
        from notifications.queue import enqueue_in_transaction
        from release_engine.caged import EARN_BACK_DAYS, earn_back_in_transaction
        for slip in earn_back_in_transaction(tx, user_id=self._user, now=now, local_day=lambda at: self._cfg.local(at).date(),
                                             day_end=lambda d: self._bounds(d)[1]):
            decision("daily_evaluation", "One token of a two-token slip came back after clean days without another slip.",
                     slip_day=slip.isoformat(), days=EARN_BACK_DAYS)
            enqueue_in_transaction(tx, user_id=self._user, kind="token_earned_back", dedupe_key=f"token_earned_back:{self._user}:{slip.isoformat()}",
                                   now=now, text=f"{EARN_BACK_DAYS} clean days without another slip since you came on {slip:%A} {slip.day} {slip:%b}: "
                                                 "one of the two tokens it cost comes back.")

    def _record_paused(self, day: date, facts: DayFacts, score: Decimal, now: datetime, counted: DayWorkouts | None = None) -> bool:
        points = counted.points if counted is not None else Decimal(0)       # D273: a workout counts on a paused day too; a token waits for the next day

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM daily_evaluations WHERE user_id = ? AND local_date = ?", (self._user, day.isoformat())):
                return False
            pool_row = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (self._user,))
            streak_row = tx.fetch_one("SELECT streak FROM clean_streak_state WHERE user_id = ?", (self._user,))
            pool = Decimal(str(pool_row["pool"])) if pool_row else Decimal(0)
            if counted is not None:
                self.workouts.record_in_transaction(tx, day, counted, token=False)
            if facts.cost or points:                         # audit 2026-11-30: a paused day earns nothing, but its costs still count
                pool = max(Decimal(0), pool + points - Decimal(str(facts.cost))).quantize(Decimal("0.000001"))
                tx.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES (?, ?, ?) "
                           "ON CONFLICT(user_id) DO UPDATE SET pool = excluded.pool, updated_at = excluded.updated_at", (self._user, str(pool), _iso(now)))
                pool_row = {"pool": str(pool)}
            tx.execute(
                "INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, "
                "violations, trust_used, progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at, paused) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, '0', ?, 1)",
                (self._user, day.isoformat(), facts.goals_assigned, facts.goals_met, facts.check_ins_due, facts.check_ins_ok, facts.violations,
                 str(score), str(points) if points else "0", pool_row["pool"] if pool_row else "0", int(streak_row["streak"]) if streak_row else 0, _iso(now)))
            self._earn_back_in_transaction(tx, now)
            write_event(tx, DomainEvent(
                event_type="daily_evaluation.completed", source_module="system",
                payload={"local_date": day.isoformat(), "tokens_earned": 0, "clean": False, "streak": int(streak_row["streak"]) if streak_row else 0,
                         "paused": True, "trust_domain": self._domain},
                occurred_at=now))
            return True

        return bool(apply_transition(self._core, write=write))


def correct_days_as_paused(core: CoreDatabase, user_id: str, days: list[date], *, reason: str, now: datetime, tell: str | None = None) -> list[str]:
    """Owner, 2026-11-28 ("Take it back"): days that were evaluated as locked days although he was unlocked (the lock ended while the bot
    was off) are turned into paused days: their progress comes off the pool (never below 0), the streak goes back to the day before.
    Only the newest evaluated days, none of which earned a token; anything else changes nothing. The original numbers stay in the event.
    Idempotent: a day already paused is left alone. Returns the dates corrected.
    D268: the training streak goes back too, the forecast notice about such a day is taken back while it waits, lines that grew for it shrink
    again (lines/service.py hears the event), and `tell` is sent to the wearer in the same transaction."""
    wanted = sorted({d.isoformat() for d in days})
    if not wanted:
        return []

    from notifications.queue import enqueue_in_transaction, withdraw_in_transaction

    def write(tx: Transaction, _s: object) -> list[str]:
        rows = [dict(r) for r in tx.fetch_all("SELECT * FROM daily_evaluations WHERE user_id = ? AND local_date >= ? ORDER BY local_date",
                                              (user_id, wanted[0]))]
        if not rows or any(r["local_date"] not in wanted for r in rows):
            return []                                        # a later day was evaluated since: not the newest days any more
        todo = [r for r in rows if not r["paused"]]
        if not todo or any(int(r["tokens_earned"] or 0) for r in todo):
            return []
        kept = {r["local_date"]: paid_on_in_transaction(tx, user_id, r["local_date"]) for r in todo}      # D273: workout points stay his
        taken = sum((Decimal(str(r["progress"] or 0)) - kept[r["local_date"]] for r in todo), Decimal(0))
        pool_row = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (user_id,))
        pool = Decimal(pool_row["pool"]) if pool_row else Decimal(0)
        new_pool = max(Decimal(0), pool - taken)
        before = tx.fetch_one("SELECT streak_after FROM daily_evaluations WHERE user_id = ? AND local_date < ? ORDER BY local_date DESC LIMIT 1",
                              (user_id, wanted[0]))
        streak = int(before["streak_after"]) if before is not None else 0
        for r in todo:
            tx.execute("UPDATE daily_evaluations SET paused = 1, progress = ?, clean = 0, bonus = '0', pool_after = ?, streak_after = ?, "
                       "training_streak_after = NULL, milestone_bonus = NULL "
                       "WHERE user_id = ? AND local_date = ?", (str(kept[r["local_date"]] or 0), str(new_pool), streak, user_id, r["local_date"]))
            withdraw_in_transaction(tx, f"release_token_forecast:{user_id}:{r['local_date']}")
        tx.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES (?, ?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET pool = excluded.pool, updated_at = excluded.updated_at", (user_id, str(new_pool), _iso(now)))
        tx.execute("INSERT INTO clean_streak_state (user_id, streak, updated_at) VALUES (?, ?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET streak = excluded.streak, updated_at = excluded.updated_at", (user_id, streak, _iso(now)))
        write_event(tx, DomainEvent(
            event_type="daily_evaluation.corrected", source_module="system", occurred_at=now,
            payload={"reason": reason, "pool_before": str(pool), "pool_after": str(new_pool), "streak_after": streak,
                     "days": [{"local_date": r["local_date"], "progress": r["progress"], "clean": r["clean"], "streak_after": r["streak_after"],
                               "bonus": r["bonus"], "pool_after": r["pool_after"]} for r in todo]}))
        if tell:
            enqueue_in_transaction(tx, user_id=user_id, kind="daily_evaluation", dedupe_key=f"daily_evaluation:corrected:{todo[-1]['local_date']}",
                                   text=tell, now=now)
        return [r["local_date"] for r in todo]

    done = apply_transition(core, write=write) or []
    if done:
        logger.info("Daily evaluations corrected to paused days: %s (%s).", ", ".join(done), reason)
    return list(done)


def credit_day(core: CoreDatabase, user_id: str, day: date, amount: Decimal, *, reason: str, now: datetime) -> Decimal | None:
    """D283 (owner, 2026-12-23): progress the newest evaluated day lost through the bot's own mistake is added back, once per day. Nothing else of the day
    changes, and no token is paid here: a pool that reaches the threshold pays at the next evaluation. The old numbers stay in the event. The new pool, or
    None when nothing was changed."""
    if not amount.is_finite() or not Decimal(0) < amount <= Decimal(1):
        return None

    def write(tx: Transaction, _s: object) -> Decimal | None:
        row = tx.fetch_one("SELECT * FROM daily_evaluations WHERE user_id = ? ORDER BY local_date DESC LIMIT 1", (user_id,))
        pool_row = tx.fetch_one("SELECT pool FROM token_pool_state WHERE user_id = ?", (user_id,))
        if row is None or pool_row is None or row["local_date"] != day.isoformat() or row["paused"]:
            return None
        if any(json.loads(e["payload_json"]).get("local_date") == day.isoformat() for e in
               tx.fetch_all("SELECT payload_json FROM domain_events WHERE event_type = 'daily_evaluation.credited'")):
            return None
        pool = Decimal(pool_row["pool"])
        new_pool = pool + amount
        tx.execute("UPDATE token_pool_state SET pool = ?, updated_at = ? WHERE user_id = ?", (str(new_pool), _iso(now), user_id))
        tx.execute("UPDATE daily_evaluations SET progress = ?, pool_after = ? WHERE user_id = ? AND local_date = ?",
                   (str(Decimal(row["progress"]) + amount), str(new_pool), user_id, day.isoformat()))
        write_event(tx, DomainEvent(event_type="daily_evaluation.credited", source_module="system", occurred_at=now, payload={
            "local_date": day.isoformat(), "reason": reason, "amount": str(amount), "progress_before": row["progress"], "pool_before": str(pool),
            "pool_after": str(new_pool)}))
        return new_pool

    done = apply_transition(core, write=write)
    if done is not None:
        logger.info("Progress was added back for %s (%s).", day.isoformat(), reason)
    return done
