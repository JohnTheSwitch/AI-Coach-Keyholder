"""
health_data/service.py

Sleep, one night per morning: Apple's Sleep Score from his screenshot (`sleep_photo.py`, or Claude's `sleep-score-record`), with the hours
asleep the page shows. Only writer of `health_sleep` (migration 110).

D141 (owner, 2026-12-07, "removing tailscale is yes"): the Apple Health export (Health Auto Export over Tailscale or the home network) is
removed with its receiver and the Watch-workout proof. Its nights from 1-5 Dec stay in `health_sleep` and still get a score from
`sleep_score` (no Apple score was sent for them); `health_workouts` stays empty and unread.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso

__all__ = ["HealthData", "get_sleep_hours", "get_sleep_nights", "get_sleep_score", "sleep_score", "SHORT_NIGHT_HOURS"]

SHORT_NIGHT_HOURS = 6.0          # owner, 2026-12-01 ("Sleep-aware days"): a night under this is a short night


# Owner, 2026-12-02 (his Apple Watch "Sleep Score": duration 50, bedtime 30, interruptions 20; "OK" 70+, "High" 85+): the same three parts,
# for the export's nights of 1-5 Dec that have no Apple score. Close to Apple's number, not the same.
SCORE_FULL_HOURS, SCORE_ZERO_HOURS = 8.0, 4.0        # duration: 0 points at 4 h asleep, all 50 at 8 h
BEDTIME_FREE_MIN, BEDTIME_ZERO_MIN = 30.0, 120.0     # bedtime: all 30 within 30 min of his usual bedtime, 0 from 2 h off
AWAKE_FREE_MIN, AWAKE_ZERO_MIN = 10.0, 70.0          # interruptions: all 20 up to 10 min awake, 0 from 70 min
BEDTIME_HISTORY_NIGHTS, BEDTIME_MIN_NIGHTS = 14, 3


def _scale(value: float, free: float, zero: float) -> float:
    """1.0 up to `free`, 0.0 from `zero`, linear between."""
    return 1.0 if value <= free else 0.0 if value >= zero else (zero - value) / (zero - free)


def _minutes_from_noon(at: datetime) -> float:
    """A bedtime as minutes after 12:00, so 23:45 and 00:30 sit next to each other."""
    return ((at.hour - 12) % 24) * 60 + at.minute + at.second / 60


def sleep_score(asleep_hours: float, *, bedtime: datetime | None = None, usual: list[datetime] = (), awake_hours: float | None = None) -> int:
    """0..100. Parts without data (no bedtime history yet, no awake time) are left out and the rest scaled up, never guessed."""
    parts = [(50.0, max(0.0, min(1.0, (asleep_hours - SCORE_ZERO_HOURS) / (SCORE_FULL_HOURS - SCORE_ZERO_HOURS))))]
    if bedtime is not None and len(usual) >= BEDTIME_MIN_NIGHTS:
        mean = sum(_minutes_from_noon(u) for u in usual) / len(usual)
        parts.append((30.0, _scale(abs(_minutes_from_noon(bedtime) - mean), BEDTIME_FREE_MIN, BEDTIME_ZERO_MIN)))
    if awake_hours is not None and awake_hours >= 0:
        parts.append((20.0, _scale(awake_hours * 60, AWAKE_FREE_MIN, AWAKE_ZERO_MIN)))
    return round(100 * sum(w * f for w, f in parts) / sum(w for w, _f in parts))


def get_sleep_score(core: CoreDatabase, user_id: str, night_date: str, local: Callable[[datetime], datetime]) -> int | None:
    """Read-only (owner, 2026-12-02, the sleep bonus): the score of the night that ended on `night_date`, or None when nothing arrived.
    `local` turns a stored UTC time into his local time (bedtimes compare on the wall clock)."""
    from infrastructure.time_format import parse_iso
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT * FROM health_sleep WHERE user_id = ? AND night_date = ?", (user_id, night_date))
        if row is None:
            return None
        # Owner, 2026-12-03: Apple's own score, entered by Claude from his screenshot, is the night's score when present.
        if "apple_score" in row.keys() and row["apple_score"] is not None:
            return int(row["apple_score"])
        if row["asleep_hours"] is None:
            return None
        before = tx.fetch_all("SELECT sleep_start FROM health_sleep WHERE user_id = ? AND night_date < ? AND sleep_start IS NOT NULL "
                              "ORDER BY night_date DESC LIMIT ?", (user_id, night_date, BEDTIME_HISTORY_NIGHTS))
    keys = row.keys()
    start = local(parse_iso(row["sleep_start"])) if row["sleep_start"] else None
    awake = row["awake_hours"] if "awake_hours" in keys else None
    return sleep_score(float(row["asleep_hours"]), bedtime=start, usual=[local(parse_iso(r["sleep_start"])) for r in before],
                       awake_hours=None if awake is None else float(awake))


def get_sleep_nights(core: CoreDatabase, user_id: str, start: str, end: str,
                     local: Callable[[datetime], datetime] = lambda d: d) -> list[dict]:
    """Read-only (D115, owner 2026-12-05: the sleep chart in the Sunday review): {night_date, score, asleep_hours} for each night from
    `start` to `end` (inclusive local dates) that has data; the score as `get_sleep_score` gives it (Apple's own when he sent it)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT night_date, asleep_hours FROM health_sleep WHERE user_id = ? AND night_date BETWEEN ? AND ? "
                            "ORDER BY night_date", (user_id, start, end))
    return [{"night_date": r["night_date"], "asleep_hours": r["asleep_hours"],
             "score": get_sleep_score(core, user_id, r["night_date"], local)} for r in rows]


def get_sleep_hours(core: CoreDatabase, user_id: str, night_date: str) -> float | None:
    """Read-only (owner, 2026-12-02, the sleep bonus): hours asleep in the night that ended on `night_date` (local), or None."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT asleep_hours FROM health_sleep WHERE user_id = ? AND night_date = ?", (user_id, night_date))
    return None if row is None or row["asleep_hours"] is None else float(row["asleep_hours"])


class HealthData:
    def __init__(self, core: CoreDatabase, *, user_id: str, local_date: Callable[[datetime], date]) -> None:
        self._core = core
        self.user_id = user_id
        self._local_date = local_date

    def get_apple_score(self, night_date: date) -> int | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT apple_score FROM health_sleep WHERE user_id = ? AND night_date = ?", (self.user_id, night_date.isoformat()))
        return None if row is None or row["apple_score"] is None else int(row["apple_score"])

    def record_apple_score(self, night_date: date, score: int, *, asleep_hours: float | None, sleep_start: datetime | None,
                           now: datetime, entered_by: str = "entered by Claude") -> None:
        """Apple's Sleep Score for the night that ended on `night_date`, read from his screenshot (the image model, or Claude's
        `sleep-score-record`, owner 2026-12-03). Hours and bedtime fill in only what is not there yet."""
        if not 0 <= int(score) <= 100:
            raise ValueError("a sleep score is 0..100")
        if asleep_hours is not None and not 0 <= float(asleep_hours) <= 24:
            raise ValueError("hours asleep are 0..24")

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO health_sleep (user_id, night_date, asleep_hours, sleep_start, source, received_at, apple_score) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, night_date) DO UPDATE SET apple_score = excluded.apple_score, "
                       "asleep_hours = COALESCE(health_sleep.asleep_hours, excluded.asleep_hours), "
                       "sleep_start = COALESCE(health_sleep.sleep_start, excluded.sleep_start)",
                       (self.user_id, night_date.isoformat(), None if asleep_hours is None else round(float(asleep_hours), 2),
                        _iso(sleep_start) if sleep_start else None, f"Apple Sleep Score (screenshot, {entered_by})", _iso(now), int(score)))

            from notifications.queue import withdraw_in_transaction
            withdraw_in_transaction(tx, f"sleep_photo:ask:{night_date.isoformat()}")   # D111: answered before the question went out

        apply_transition(self._core, write=write)
        decision("health_data", f"Apple Sleep Score recorded ({entered_by}).", night_date=night_date.isoformat(), score=int(score))

    def get_sleep_hours(self, night_date: date) -> float | None:
        """Read-only: hours asleep in the night that ended on `night_date` (local), or None when nothing arrived."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT asleep_hours FROM health_sleep WHERE user_id = ? AND night_date = ?", (self.user_id, night_date.isoformat()))
        return None if row is None or row["asleep_hours"] is None else float(row["asleep_hours"])

    def short_night(self, day: date) -> bool:
        hours = self.get_sleep_hours(day)
        return hours is not None and hours < SHORT_NIGHT_HOURS
