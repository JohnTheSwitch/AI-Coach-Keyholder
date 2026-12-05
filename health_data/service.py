"""
health_data/service.py

Owner, 2026-12-01 ("Could we connect it to apple health?"; Apple Watch; "Workout proof", "Sleep-aware days"): his iPhone's Health Auto Export
(REST API automation, JSON, export version 2) posts sleep and workouts here. Only two things are kept: a night's sleep (summarized per day) and
workouts. Everything is provider-reported; a workout counts as proof only when the Apple Watch recorded it (never one typed into the Health app)
and it looks like real training (`is_training_proof`).

The JSON shape (help.healthyapps.dev, export format v2): {"data": {"metrics": [{"name": "sleep_analysis", "units": "hr", "data": [{"date",
"totalSleep", "asleep", "core", "deep", "rem", "awake", "sleepStart", "sleepEnd", "inBed", "source"}]}], "workouts": [{"id", "name", "start",
"end", "duration" (seconds), "source": {"name", "identifier"}, "heartRate": {"avg": {"qty"}}, "avgHeartRate": {"qty"},
"activeEnergyBurned": {"qty", "units"}}]}}; dates "yyyy-MM-dd HH:mm:ss Z". Unknown or malformed parts are skipped, never guessed.

Owner, 2026-12-05 (first real export): summarized per day, a nap is counted into the night (4 Dec: a 17:14 nap made 5 Dec's "bedtime" 17:14
and added its hours). With "Summarize Data" off the export sends each sleep stage as its own entry ({"startDate", "endDate", "value": "Core" |
"Deep" | "REM" | "Asleep" | "Awake" | "In Bed", "qty", "source"}); those are grouped into sessions (a gap over SESSION_GAP splits) and each
morning keeps its longest session as the night (at least MIN_NIGHT_HOURS asleep), so a nap is never the night and never adds to it.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.health_data")

__all__ = ["HealthData", "get_sleep_hours", "get_sleep_score", "sleep_score", "parse_hae_date", "is_training_proof", "SHORT_NIGHT_HOURS", "STRENGTH_NAMES", "MIN_PROOF_MINUTES", "MIN_PROOF_AVG_HR"]

SHORT_NIGHT_HOURS = 6.0          # owner, 2026-12-01 ("Sleep-aware days"): a night under this is a short night
STRENGTH_NAMES = ("strength", "core training", "high intensity interval", "cross training", "mixed cardio")
MIN_PROOF_MINUTES = 30.0         # a session is at least this long
MIN_PROOF_AVG_HR = 85.0          # and the heart worked (a watch left running on the desk sits near resting)
MAX_WORKOUTS_PER_POST = 500
SESSION_GAP = timedelta(minutes=90)        # D111: stages further apart than this are separate sleeps (a nap and the night)
MIN_NIGHT_HOURS = 2.0                      # a session with less sleep than this is never a night (a nap)
_ASLEEP_STAGES = {"core", "deep", "rem", "asleep", "asleepcore", "asleepdeep", "asleeprem", "asleepunspecified", "unspecified"}
_AWAKE_STAGES = {"awake"}


# Owner, 2026-12-02 (his Apple Watch "Sleep Score": duration 50, bedtime 30, interruptions 20; "OK" 70+, "High" 85+): the same three parts from
# what Health Auto Export sends. Close to Apple's number, not the same: Apple's own score is not in the export.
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


def parse_hae_date(value) -> datetime | None:
    """'2024-02-06 14:30:00 -0800' (also tolerates ISO 8601); None when unreadable."""
    if not isinstance(value, str) or not value.strip():
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(value.strip())
        return parsed if parsed.tzinfo is not None else None
    except ValueError:
        return None


def _num(value) -> float | None:
    if isinstance(value, dict):
        value = value.get("qty")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _source_name(value) -> str:
    if isinstance(value, dict):
        return str(value.get("name") or value.get("identifier") or "")[:80]
    return str(value or "")[:80]


def is_training_proof(workout: dict) -> bool:
    """A strength-type workout recorded by the Apple Watch, long enough and with a working heart rate."""
    name = str(workout.get("name") or "").lower()
    source = str(workout.get("source") or "").lower()
    avg = workout.get("avg_hr")
    return (any(k in name for k in STRENGTH_NAMES) and "watch" in source and float(workout.get("duration_min") or 0) >= MIN_PROOF_MINUTES
            and avg is not None and float(avg) >= MIN_PROOF_AVG_HR)


class HealthData:
    def __init__(self, core: CoreDatabase, *, user_id: str, local_date: Callable[[datetime], date]) -> None:
        self._core = core
        self.user_id = user_id
        self._local_date = local_date

    # ------------------------------------------------------------------ ingest

    def ingest(self, payload: dict, now: datetime) -> dict:
        """Stores what it can read; returns counts. Never raises on a malformed payload (it reports what was skipped)."""
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            return {"nights": 0, "workouts": 0, "skipped": 1}
        nights, workouts, skipped, stages, odd = [], [], 0, [], set()
        for metric in data.get("metrics") or []:
            if not isinstance(metric, dict) or metric.get("name") != "sleep_analysis":
                continue
            for entry in metric.get("data") or []:
                if isinstance(entry, dict) and "sleepEnd" not in entry and "inBedEnd" not in entry and "value" in entry:
                    stage = self._stage(entry)
                    if stage is None:
                        skipped += 1
                        odd.update(str(k)[:20] for k in entry)
                    else:
                        stages.append(stage)
                    continue
                night = self._night(entry)
                if night is None:
                    skipped += 1
                    if isinstance(entry, dict):
                        odd.update(str(k)[:20] for k in entry)
                else:
                    nights.append(night)
        nights.extend(self._nights_from_stages(stages))
        if odd:                                  # field names only (never values), to see an export shape this code does not know
            decision("health_data", "Sleep entries in an unknown shape were skipped.", fields=sorted(odd)[:20])
        for w in (data.get("workouts") or [])[:MAX_WORKOUTS_PER_POST]:
            row = self._workout(w)
            if row is None:
                skipped += 1
            else:
                workouts.append(row)

        def write(tx: Transaction, _s: object) -> None:
            from notifications.queue import withdraw_in_transaction
            for n in nights:
                withdraw_in_transaction(tx, f"sleep_photo:ask:{n['night_date']}")     # D111: the night came; no screenshot question
                tx.execute("INSERT INTO health_sleep (user_id, night_date, asleep_hours, in_bed_hours, sleep_start, sleep_end, source, received_at, "
                           "awake_hours) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, night_date) DO UPDATE SET asleep_hours = excluded.asleep_hours, "
                           "in_bed_hours = excluded.in_bed_hours, sleep_start = excluded.sleep_start, sleep_end = excluded.sleep_end, "
                           "source = excluded.source, received_at = excluded.received_at, awake_hours = excluded.awake_hours",
                           (self.user_id, n["night_date"], n["asleep"], n["in_bed"], n["start"], n["end"], n["source"], _iso(now), n["awake"]))
            for w in workouts:
                tx.execute("INSERT OR IGNORE INTO health_workouts (id, user_id, name, start_at, end_at, local_date, duration_min, avg_hr, active_kcal, "
                           "source, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (w["id"], self.user_id, w["name"], w["start"], w["end"], w["local_date"], w["duration_min"], w["avg_hr"], w["kcal"],
                            w["source"], _iso(now)))

        if nights or workouts:
            apply_transition(self._core, write=write)
        decision("health_data", "Health data received.", nights=len(nights), workouts=len(workouts), skipped=skipped)
        return {"nights": len(nights), "workouts": len(workouts), "skipped": skipped}

    def get_apple_score(self, night_date: date) -> int | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT apple_score FROM health_sleep WHERE user_id = ? AND night_date = ?", (self.user_id, night_date.isoformat()))
        return None if row is None or row["apple_score"] is None else int(row["apple_score"])

    def record_apple_score(self, night_date: date, score: int, *, asleep_hours: float | None, sleep_start: datetime | None,
                           now: datetime, entered_by: str = "entered by Claude") -> None:
        """Claude's `sleep-score-record` (owner, 2026-12-03, before Tailscale is set up): Apple's Sleep Score for the night that ended on
        `night_date`, read from his screenshot. Hours and bedtime fill in only what no export sent; a later export keeps the score."""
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

    @staticmethod
    def _stage(entry: dict) -> tuple[datetime, datetime, str, str] | None:
        start, end = parse_hae_date(entry.get("startDate")), parse_hae_date(entry.get("endDate"))
        value = str(entry.get("value") or "").replace(" ", "").replace("_", "").lower()
        if start is None or end is None or not start < end <= start + timedelta(hours=24) or not value:
            return None
        return start, end, value, _source_name(entry.get("source"))

    def _nights_from_stages(self, stages: list) -> list[dict]:
        """D111: stage entries -> one night per morning: the longest session ending that local day, never a nap."""
        sessions: list[list] = []
        for st in sorted(stages, key=lambda x: x[0]):
            if sessions and st[0] - max(x[1] for x in sessions[-1]) <= SESSION_GAP:
                sessions[-1].append(st)
            else:
                sessions.append([st])
        best: dict[str, dict] = {}
        # The oldest session may be cut by the export's date range (a night starting before it): with later ones present it is left out;
        # an earlier post already brought it whole.
        for session in (sessions[1:] if len(sessions) > 1 else sessions):
            asleep = [x for x in session if x[2] in _ASLEEP_STAGES]
            hours = sum((x[1] - x[0]).total_seconds() for x in asleep) / 3600
            if hours < MIN_NIGHT_HOURS:
                continue
            awake = sum((x[1] - x[0]).total_seconds() for x in session if x[2] in _AWAKE_STAGES) / 3600
            start, end = min(x[0] for x in asleep), max(x[1] for x in session)
            night = {"night_date": self._local_date(end).isoformat(), "asleep": round(hours, 2), "in_bed": None, "awake": round(awake, 3),
                     "start": _iso(start), "end": _iso(end), "source": session[0][3]}
            if night["night_date"] not in best or hours > best[night["night_date"]]["asleep"]:
                best[night["night_date"]] = night
        return list(best.values())

    def _night(self, entry) -> dict | None:
        if not isinstance(entry, dict):
            return None
        end = parse_hae_date(entry.get("sleepEnd")) or parse_hae_date(entry.get("inBedEnd"))
        if end is None:
            return None
        total = _num(entry.get("totalSleep"))
        if total is None:
            parts = [_num(entry.get(k)) for k in ("asleep", "core", "deep", "rem")]
            total = sum(p for p in parts if p is not None) if any(p is not None for p in parts) else None
        if total is None or not 0 <= total <= 24:
            return None
        start = parse_hae_date(entry.get("sleepStart")) or parse_hae_date(entry.get("inBedStart"))
        in_bed = _num(entry.get("inBed"))
        awake = _num(entry.get("awake"))
        return {"night_date": self._local_date(end).isoformat(), "asleep": round(total, 2), "in_bed": in_bed,
                "awake": awake if awake is not None and 0 <= awake <= 24 else None,
                "start": _iso(start) if start else None, "end": _iso(end), "source": _source_name(entry.get("source"))}

    def _workout(self, w) -> dict | None:
        if not isinstance(w, dict):
            return None
        start, end = parse_hae_date(w.get("start")), parse_hae_date(w.get("end"))
        if start is None or end is None or end <= start:
            return None
        seconds = _num(w.get("duration"))
        minutes = seconds / 60 if seconds is not None else (end - start).total_seconds() / 60
        hr = w.get("heartRate") if isinstance(w.get("heartRate"), dict) else {}
        avg = _num(hr.get("avg")) if hr else None
        if avg is None:
            avg = _num(w.get("avgHeartRate"))
        wid = str(w.get("id") or f"{w.get('name')}:{_iso(start)}")[:120]
        return {"id": wid, "name": str(w.get("name") or "Workout")[:80], "start": _iso(start), "end": _iso(end),
                "local_date": self._local_date(start).isoformat(), "duration_min": round(minutes, 1), "avg_hr": avg,
                "kcal": _num(w.get("activeEnergyBurned")) or _num(w.get("activeEnergy")), "source": _source_name(w.get("source"))}

    # ------------------------------------------------------------------ reads

    def get_last_delivery_at(self) -> datetime | None:
        """Read-only (D112): when the export last delivered anything (a screenshot's own row does not count), or None."""
        from infrastructure.time_format import parse_iso
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT MAX(at) AS at FROM (SELECT received_at AS at FROM health_sleep WHERE user_id = ? "
                               "AND COALESCE(source, '') NOT LIKE 'Apple Sleep Score%' UNION ALL SELECT received_at FROM health_workouts "
                               "WHERE user_id = ?)", (self.user_id, self.user_id))
        return parse_iso(row["at"]) if row is not None and row["at"] else None

    def get_sleep_hours(self, night_date: date) -> float | None:
        """Read-only: hours asleep in the night that ended on `night_date` (local), or None when nothing arrived."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT asleep_hours FROM health_sleep WHERE user_id = ? AND night_date = ?", (self.user_id, night_date.isoformat()))
        return None if row is None or row["asleep_hours"] is None else float(row["asleep_hours"])

    def short_night(self, day: date) -> bool:
        hours = self.get_sleep_hours(day)
        return hours is not None and hours < SHORT_NIGHT_HOURS

    def get_training_proof(self, local_date: str) -> dict | None:
        """Read-only: the day's Watch-recorded training workout that counts as proof (the longest), or None."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM health_workouts WHERE user_id = ? AND local_date = ? ORDER BY duration_min DESC",
                                                  (self.user_id, local_date))]
        return next((r for r in rows if is_training_proof(r)), None)

    def recent(self, days: int, today: date) -> dict:
        """Read-only, for Claude's status: the last nights and workouts."""
        from datetime import timedelta
        lo = (today - timedelta(days=days)).isoformat()
        with self._core.transaction() as tx:
            nights = [dict(r) for r in tx.fetch_all("SELECT night_date, asleep_hours FROM health_sleep WHERE user_id = ? AND night_date >= ? "
                                                    "ORDER BY night_date", (self.user_id, lo))]
            workouts = [dict(r) for r in tx.fetch_all("SELECT local_date, name, duration_min, avg_hr, source FROM health_workouts WHERE user_id = ? "
                                                      "AND local_date >= ? ORDER BY start_at", (self.user_id, lo))]
        return {"nights": nights, "workouts": workouts}
