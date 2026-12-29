"""
release_engine/token_workouts.py

D273 (owner, 2026-12-22: "a full upper body and full leg day should be needed"): under this rule every token needs one verified full
upper-body workout and one verified full leg workout since the last token. Points keep collecting meanwhile, so nothing is lost; one pair
pays one token.

1. Points: a clean day counts half (CLEAN_FACTOR); WORKOUT_POINTS and WEEK_POINTS replace the older training bonuses. A workout's points always
   count, also on a paused day or one with an incident, and also when its photo is confirmed after the day was evaluated.
2. Rest: one paid workout a day, MAX_PAID in any 7 days. A workout over the limit still counts toward the pair.
3. In force only from the relock after the first release confirmed after `arm` (owner: "only after I relock after my next release"). D318 (owner,
   2026-12-29): `rearm_at` sets a rule that had started back to waiting; it starts with his next lock, however the one at that time ended, and
   never during a health break.
4. Waived while illness or injury has kept him from full workouts for HEALTH_DAYS, and once points have been ready for LONGEST_WAIT days (owner,
   2026-12-06: "I will always eventually get released even if I missed all the workouts").

Owns token_workout_rule and token_workouts (migration 145). It decides no release and touches no lock; system/daily_evaluation.py applies it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso, parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["TokenWorkouts", "DayWorkouts", "CLEAN_FACTOR", "WORKOUT_POINTS", "WEEK_POINTS", "MAX_PAID", "HEALTH_DAYS", "LONGEST_WAIT",
           "drop_day_in_transaction", "paid_on_in_transaction", "credit_by_claude"]

CLEAN_FACTOR = Decimal("0.5")
WORKOUT_POINTS = {"upper": Decimal("0.50"), "legs": Decimal("0.60"), "short": Decimal("0.25")}
WEEK_POINTS = Decimal("0.25")
MAX_PAID = 4
HEALTH_DAYS = 7
LONGEST_WAIT = 28
NAMES = {"upper": "a full upper body workout", "legs": "a full leg workout"}
STARTED = ("You're locked again, so the token rule starts now: every token needs one full upper body and one full leg "
           "workout. Workouts earn more, plain clean days less, and your points wait until the pair is done. Plans still cost nothing, and "
           "health always comes first.")


@dataclass(frozen=True)
class DayWorkouts:
    rows: tuple[tuple[str, str, str, Decimal], ...] = ()      # (ref, kind, local_date, amount) counted with this day
    missing: tuple[str, ...] = ()                             # what the next token still needs
    waived: bool = False                                      # illness or injury: no pair needed now

    @property
    def points(self) -> Decimal:
        return sum((r[3] for r in self.rows), Decimal(0))

    @property
    def waits_for(self) -> str | None:
        return None if self.waived or not self.missing else " and ".join(NAMES[k] for k in self.missing)


def kind_of(catalog_key: str) -> str | None:
    name = catalog_key.removeprefix("training:")
    if name.startswith("short:"):
        return "short"
    return "upper" if name == "upper" else "legs" if name.startswith("legs") else None


def paid_on_in_transaction(tx: Transaction, user_id: str, day: str) -> Decimal:
    """The workout points added with the evaluation of `day`."""
    return sum((Decimal(r["amount"]) for r in tx.fetch_all("SELECT amount FROM token_workouts WHERE user_id = ? AND paid_on = ?", (user_id, day))), Decimal(0))


def drop_day_in_transaction(tx: Transaction, user_id: str, day: str) -> None:
    """`day` is evaluated again: what was counted with it is counted anew."""
    tx.execute("DELETE FROM token_workouts WHERE user_id = ? AND paid_on = ? AND token_day IS NULL", (user_id, day))


def credit_by_claude(core: CoreDatabase, *, user_id: str, kind: str, day: date, reason: str, now: datetime) -> bool:
    """D319 (owner, 2026-12-29): a full workout shown to Claude that the bot set no session for is one half of the next pair. No points. False: that
    half is already there."""
    if kind not in NAMES or not (reason or "").strip():
        raise ValueError("kind must be upper or legs, and a reason is required")

    def write(tx: Transaction, _s: object) -> bool:
        if tx.fetch_one("SELECT 1 FROM token_workouts WHERE user_id = ? AND kind = ? AND token_day IS NULL", (user_id, kind)):
            return False
        ref = f"credit:{kind}:{day.isoformat()}"
        if tx.fetch_one("SELECT 1 FROM token_workouts WHERE user_id = ? AND ref = ?", (user_id, ref)):
            return False                                   # that workout already paid a token
        tx.execute("INSERT INTO token_workouts (ref, user_id, kind, local_date, paid_on, amount) VALUES (?, ?, ?, ?, 'credit', '0')",
                   (ref, user_id, kind, day.isoformat()))
        write_event(tx, DomainEvent(event_type="token_workouts.credited", source_module="release_engine", occurred_at=now,
                                    payload={"kind": kind, "local_date": day.isoformat(), "by": "claude"}))
        return True

    done = bool(apply_transition(core, write=write))
    if done:
        decision("token_workouts", "Claude counted a workout toward the next token's pair.", kind=kind, day=day.isoformat(), reason=reason)
    return done


class TokenWorkouts:
    def __init__(self, core: CoreDatabase, *, user_id: str, local: Callable[[datetime], datetime],
                 sessions: Callable[[str, str], list[dict]], last_release: Callable[[], tuple[str, datetime] | None],
                 relocked_since: Callable[[datetime], datetime | None], rearm_at: datetime | None = None,
                 new_lock_since: Callable[[datetime], datetime | None] = lambda at: None,
                 resting: Callable[[datetime], bool] = lambda now: False, rested_at: Callable[[], datetime | None] = lambda: None) -> None:
        """`sessions(start, end)`: the training tasks of those local dates (obedience.service.get_training_rows); `last_release()`: the newest confirmed
        release; `relocked_since(at)`: when he was locked again after a release at `at`, or None while that is not known. D318: `new_lock_since(at)`: the first reading of another lock than
        the one worn at `at`; `resting(now)`: a health break runs; `rested_at()`: when the last one ended."""
        self._rearm_at, self._new_lock, self._resting, self._rested_at = rearm_at, new_lock_since, resting, rested_at
        self._core, self._user, self._local = core, user_id, local
        self._sessions, self._last_release, self._relocked = sessions, last_release, relocked_since

    # ------------------------------------------------------------------ when it is in force

    def _rule(self) -> dict | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM token_workout_rule WHERE user_id = ?", (self._user,))
        return None if row is None else dict(row)

    def arm(self, now: datetime) -> None:
        """The rule waits for his next release from now on. Once; D318: and once more when it was armed before `rearm_at`."""
        rule = self._rule()
        if rule is not None and self._rearm_at is not None and parse_iso(rule["armed_at"]) < self._rearm_at:
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "UPDATE token_workout_rule SET armed_at = ?, release_at = NULL, started_at = NULL WHERE user_id = ?", (iso(self._rearm_at), self._user)) and None)
            decision("token_workouts", "The workout pair per token waits for his next lock.", armed_at=iso(self._rearm_at))
        if rule is None:
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "INSERT OR IGNORE INTO token_workout_rule (user_id, armed_at) VALUES (?, ?)", (self._user, iso(now))) and None)

    def start_if_relocked(self, now: datetime) -> bool:
        rule = self._rule()
        if rule is None or rule["started_at"]:
            return False
        if self._resting(now):
            return False
        armed, last = parse_iso(rule["armed_at"]), self._last_release()
        if last is not None and last[1] <= armed:
            last = None
        at = (self._relocked(last[1]) if last is not None else None) or self._new_lock(armed)
        if at is None:
            return False
        rested = self._rested_at()
        if rested is not None and at < rested <= now:
            at = rested                                    # a health break ran when he locked: it starts when the break ended

        def write(tx: Transaction, _s: object) -> bool:
            if not tx.execute("UPDATE token_workout_rule SET release_at = ?, started_at = ? WHERE user_id = ? AND started_at IS NULL",
                              (iso(last[1]) if last is not None else None, iso(at), self._user)).rowcount:
                return False
            write_event(tx, DomainEvent(event_type="token_workouts.started", source_module="release_engine", occurred_at=now,
                                        payload={"started_at": iso(at)}))
            enqueue_in_transaction(tx, user_id=self._user, kind="token_workouts", dedupe_key=f"token_workouts:started:{self._user}:{rule['armed_at']}", text=STARTED, now=now)
            return True

        started = bool(apply_transition(self._core, write=write))
        if started:
            decision("token_workouts", "The workout pair per token is in force: he is locked again.", started_at=iso(at))
        return started

    def start_day(self) -> date | None:
        """The local day he relocked; the rule applies to the days after it. None: not in force."""
        rule = self._rule()
        return self._local(parse_iso(rule["started_at"])).date() if rule is not None and rule["started_at"] else None

    def in_force(self, day: date) -> bool:
        start = self.start_day()
        return start is not None and day > start

    # ------------------------------------------------------------------ one day

    def for_day(self, day: date, *, week_complete: bool = False) -> DayWorkouts:
        """What counts with the evaluation of `day`, and what the next token still needs. Read-only."""
        start = self.start_day()
        if start is None:
            return DayWorkouts()
        since = parse_iso(self._rule()["started_at"])
        with self._core.transaction() as tx:
            known = [dict(r) for r in tx.fetch_all("SELECT * FROM token_workouts WHERE user_id = ?", (self._user,))]
        seen = {r["ref"] for r in known}
        paid = [r["local_date"] for r in known if r["kind"] != "week" and Decimal(r["amount"]) > 0]
        sessions = self._sessions(start.isoformat(), day.isoformat())
        rows: list[tuple[str, str, str, Decimal]] = []
        for s in sorted(sessions, key=lambda s: s["local_date"]):
            kind = kind_of(s["catalog_key"])
            if kind is None or s["id"] in seen or (s["status"], s["outcome"]) != ("passed", "verified"):
                continue
            if s["decided_at"] and parse_iso(s["decided_at"]) < since:
                continue
            on = date.fromisoformat(s["local_date"])
            week = [d for d in paid if on - timedelta(days=7) < date.fromisoformat(d) <= on]
            # the day he relocked was still paid by the older rule: that workout counts toward the pair only
            amount = WORKOUT_POINTS[kind] if on > start and s["local_date"] not in paid and len(week) < MAX_PAID else Decimal(0)
            if amount:
                paid.append(s["local_date"])
            rows.append((s["id"], kind, s["local_date"], amount))
        ref = f"week:{day.isoformat()}"
        if week_complete and ref not in seen:
            rows.append((ref, "week", day.isoformat(), WEEK_POINTS))
        have = {r["kind"] for r in known if r["token_day"] is None} | {r[1] for r in rows}
        return DayWorkouts(rows=tuple(rows), missing=tuple(k for k in NAMES if k not in have), waived=self._ill(sessions, day))

    @staticmethod
    def _ill(sessions: list[dict], day: date) -> bool:
        """Every full workout since at least HEALTH_DAYS ago came off for health; ones moved for plans or an exemption say nothing either way."""
        first = None
        for s in sorted(sessions, key=lambda s: s["local_date"], reverse=True):
            if kind_of(s["catalog_key"]) not in NAMES or s["outcome"] in ("plans", "exemption", "no_free_slot") or s["outcome"] is None:
                continue
            if s["outcome"] != "health_or_safety":
                break
            first = date.fromisoformat(s["local_date"])
        return first is not None and (day - first).days >= HEALTH_DAYS

    def waits_for(self, now: datetime) -> str | None:
        """For an answer or the evening summary: what the next token still needs, or None (nothing, or the rule is not in force)."""
        return self.for_day(self._local(now).date()).waits_for

    def record_in_transaction(self, tx: Transaction, day: date, counted: DayWorkouts, *, token: bool) -> None:
        for ref, kind, on, amount in counted.rows:
            tx.execute("INSERT OR IGNORE INTO token_workouts (ref, user_id, kind, local_date, paid_on, amount) VALUES (?, ?, ?, ?, ?, ?)",
                       (ref, self._user, kind, on, day.isoformat(), str(amount)))
        if token and not counted.missing:                      # this pair is used; a token without one leaves a done half for the next
            tx.execute("UPDATE token_workouts SET token_day = ? WHERE user_id = ? AND token_day IS NULL", (day.isoformat(), self._user))
