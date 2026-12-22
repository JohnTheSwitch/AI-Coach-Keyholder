"""
system/release_token_forecast.py

Owner, 2026-12-06: "new rule: Claude may tell me the expected day of my next token that will get me a release" (adopted after a warning that it is in
effect his release day), then "I think that seeing the consequences of my actions does more than the uncertainty" and "Yes, build it": the morning
after a day that pushed that day back, the bot says so. Only the DAY of the evaluation that would pay the release token, never the hour of a
release, the token count or the pool numbers. Clean days and paused days (vacation, no lock, "I have plans") get no message: plans never cost.

Pure projection plus one notice written inside the daily evaluation's own transaction (system/daily_evaluation.py).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

from infrastructure.database import Transaction
from notifications.queue import enqueue_in_transaction
from release_engine.token_pool import daily_progress

__all__ = ["expected_day", "day_words", "clean_rate_in_transaction", "moved_notice", "notify_if_moved_in_transaction", "MAX_DAYS", "RATE_DAYS"]

MAX_DAYS = 400            # further than this is no forecast
RATE_DAYS = 14            # a clean day's progress: the average of the clean, unpaused days of the last two weeks
KIND = "release_token_forecast"


def expected_day(start: date, pool: Decimal, balance: int, threshold: Decimal, rate: Decimal, cost: int = 1) -> date | None:
    """The day whose evaluation brings the balance to `cost`, if every day from `start` on adds `rate`. None when it is already there or out
    of reach."""
    if balance >= cost or rate <= 0 or threshold <= 0:
        return None
    p, b = Decimal(pool), balance
    for k in range(MAX_DAYS):
        p += rate
        while p >= threshold:
            p -= threshold
            b += 1
        if b >= cost:
            return start + timedelta(days=k)
    return None


def clean_rate_in_transaction(tx: Transaction, user_id: str, day: date, trust: Decimal, *, since: date | None = None,
                              factor: Decimal = Decimal(1)) -> Decimal:
    """`since`, `factor` (D273): only days after `since` say what a clean day is worth now; without one, a plain clean day times `factor`."""
    first = day - timedelta(days=RATE_DAYS)
    first = first if since is None else max(first, since)
    rows = tx.fetch_all("SELECT progress FROM daily_evaluations WHERE user_id = ? AND local_date > ? AND local_date <= ? AND clean = 1 "
                        "AND COALESCE(paused, 0) = 0", (user_id, first.isoformat(), day.isoformat()))
    values = [Decimal(str(r["progress"])) for r in rows if r["progress"] is not None and Decimal(str(r["progress"])) > 0]
    if values:
        return sum(values) / len(values)
    return daily_progress(0, 0, trust) * factor


def day_words(d: date) -> str:
    return f"{d:%A} {d.day} {d:%b}"


_when = day_words


def moved_notice(day: date, reason: str, before: date, after: date | None) -> str:
    where = f"from {_when(before)} to {_when(after)}" if after is not None else f"from {_when(before)} to beyond a year"
    ask = ' Ask me "what incident?" and I tell you which one.' if "incident" in reason else ""
    return (f"{_when(day)} cost you time ({reason}).{ask} The token that pays for your release moved {where}. "
            "Every clean day from now on keeps it there.")


def _reason(*, violations: int, check_ins_due: int, check_ins_ok: int, cost: Decimal) -> str:
    if violations > 0:
        return "a confirmed incident: the day earned nothing"
    if check_ins_ok < check_ins_due:
        return "a missed check-in"
    if cost > 0:
        return "an accepted temptation"
    return "less progress than a clean day"


def notify_if_moved_in_transaction(tx: Transaction, *, user_id: str, day: date, now: datetime, pool_before: Decimal, pool_after: Decimal,
                                   balance_after: int, tokens_earned: int, threshold: Decimal, trust: Decimal, violations: int,
                                   check_ins_due: int, check_ins_ok: int, cost: Decimal, rate: Decimal | None = None,
                                   waits_for: str | None = None) -> bool:
    """Compares 'this day had been clean' with what happened; True when a notice was queued."""
    if balance_after >= 1:
        return False                    # the day earned the token (found 2026-12-11 in a rehearsal: that read as "moved to beyond a year")
    if rate is None:
        rate = clean_rate_in_transaction(tx, user_id, day - timedelta(days=1), trust)
    before = expected_day(day, pool_before, balance_after - tokens_earned, threshold, rate)
    if before is None:
        return False
    after = expected_day(day + timedelta(days=1), pool_after, balance_after, threshold, rate)
    if after is not None and after <= before:
        return False
    reason = _reason(violations=violations, check_ins_due=check_ins_due, check_ins_ok=check_ins_ok, cost=cost)
    return enqueue_in_transaction(tx, user_id=user_id, kind=KIND, dedupe_key=f"release_token_forecast:{user_id}:{day.isoformat()}",
                                  text=moved_notice(day, reason, before, after) + (f" It also needs {waits_for}." if waits_for else ""), now=now)
