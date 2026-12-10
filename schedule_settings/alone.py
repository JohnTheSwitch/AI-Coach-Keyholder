"""
schedule_settings/alone.py

D161 (2026-12-10): free time is not the same as being alone. Somebody can be alone at home during the work day and have company every evening, and the
daily task was planned for the evening. `schedule alone` says when they are alone; on such a day the daily task comes only then.

    schedule alone                          what is set
    schedule alone weekdays 9:00-15:00      every Monday to Friday
    schedule alone today until 15:00        this one day (it wins over the weekday); `today none` = not alone today
    schedule alone none                     no such hours any more: tasks come in free time again

Table `schedule_alone_hours` (migration 121), written only here; event `schedule_settings.alone_hours_changed`. Like the other schedule maps the
hours are one shared in-memory map per database, so a change counts at once. It only moves WHEN a task comes: never whether it comes, never a
release, a check-in or quiet hours.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.schedule_settings")

__all__ = ["AloneHours", "alone_hours_for", "AloneSettings", "read_hours", "CLOCK", "DAY_NAMES"]

Hours = tuple[time, time]
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SHORTEST = timedelta(minutes=30)

# A clock time as people write it; "3 days" or "3 kids" is none.
CLOCK = (r"(?:\d{1,2}(?:[:.]\d{2})?\s?(?:a\.?m\b\.?|p\.?m\b\.?|o'?clock\b)?(?!\s?(?:days?|weeks?|months?|years?|hours?|hrs?|minutes?|mins?|times?|kids?|child\w*|people|%|st|nd|rd|th|\d))"
         r"|noon\b|midday\b|midnight\b)")
_PARTS = re.compile(r"(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s?(?P<ap>[ap])?\.?(?:m|$|\s|o)?")


def _clock(said: str) -> tuple[int, int, str | None] | None:
    said = " ".join((said or "").lower().split())
    if said in ("noon", "midday"):
        return 12, 0, "p"
    if said == "midnight":
        return 23, 59, "h"
    m = _PARTS.match(said)
    if m is None:
        return None
    hour, minute, half = int(m.group("h")), int(m.group("m") or 0), m.group("ap")
    if hour > 24 or minute > 59:
        return None
    if half == "p" and hour < 12:
        hour += 12
    elif half == "a" and hour == 12:
        hour = 0
    return (23, 59, "h") if hour == 24 else (hour, minute, half or ("h" if hour > 12 or hour == 0 else None))


def read_hours(start: str | None, end: str, *, now: time | None = None, day_start: time = time(7, 0)) -> Hours | None:
    """(start, end) as they meant it. A bare 1-6 is the afternoon, and an end never lies before its start ("9 to 3" ends at 15:00). Without a
    start the hours begin `now` (that day) or with the day. None when it can't be that."""
    last = _clock(end)
    first = _clock(start) if start else ((now or day_start).hour, (now or day_start).minute, "h")
    if last is None or first is None:
        return None
    h1, m1, sure1 = first
    h2, m2, sure2 = last
    if sure1 is None and 1 <= h1 <= 6:
        h1 += 12
    if sure2 is None and h2 < 12 and (h2 <= 6 or (h2, m2) <= (h1, m1)):
        h2 += 12
    if (h2, m2) <= (h1, m1):
        return None
    out = time(h1, m1), time(h2, m2)
    long_enough = timedelta(hours=h2 - h1, minutes=m2 - m1) >= SHORTEST
    return out if long_enough else None


class AloneHours:
    """day key ('0'..'6' or an ISO date) -> (start, end), or None when they are not alone that day."""

    def __init__(self, rows: dict[str, Hours | None] | None = None) -> None:
        self._rows = dict(rows or {})
        self._lock = threading.Lock()

    def all(self) -> dict[str, Hours | None]:
        with self._lock:
            return dict(self._rows)

    def known(self, day: date) -> bool:
        """They said something about this day (its date or its weekday)."""
        rows = self.all()
        return day.isoformat() in rows or str(day.weekday()) in rows

    def settled(self, day: date) -> bool:
        """D163: whether this day's hours decide when a task may come. With a weekly pattern every day is settled: a weekday they did not name is one
        on which they are not alone ("I'm alone on Wednesdays from 9 to 3" never meant a task on Monday evening)."""
        return self.known(day) or bool(self.weekly())

    def get(self, day: date) -> Hours | None:
        rows = self.all()
        return rows[day.isoformat()] if day.isoformat() in rows else rows.get(str(day.weekday()))

    def covers(self, local: datetime) -> bool:
        hours = self.get(local.date())
        return hours is not None and hours[0] <= local.time().replace(tzinfo=None) < hours[1]

    def weekly(self) -> dict[int, Hours]:
        return {int(k): v for k, v in self.all().items() if len(k) == 1 and v is not None}

    def _replace(self, rows: dict[str, Hours | None]) -> None:
        with self._lock:
            self._rows = dict(rows)


_SHARED: dict[str, AloneHours] = {}
_SHARED_LOCK = threading.Lock()


def alone_hours_for(db_path: str | Path) -> AloneHours:
    """The shared live map for this database (loaded on first use; empty without the table)."""
    key = str(Path(db_path).resolve())
    with _SHARED_LOCK:
        if key not in _SHARED:
            _SHARED[key] = AloneHours(_read(key))
        return _SHARED[key]


def _read(db_path: str) -> dict[str, Hours | None]:
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT day, start_at, end_at FROM schedule_alone_hours").fetchall()
        finally:
            conn.close()
        return {str(d): (time.fromisoformat(a), time.fromisoformat(b)) if a and b else None for d, a, b in rows}
    except Exception as exc:
        if Path(db_path).exists() and "no such table" not in str(exc):
            log_fallback(logger, "The stored alone hours could not be read; tasks come in free time.")
        return {}


_HOURS = re.compile(rf"^(?:(?:from\s+)?(?P<a>{CLOCK})\s*(?:-|–|to|until|till|til)\s*|(?:until|till|til)\s+)(?P<b>{CLOCK})$")
_DAYS = {**{n.lower(): i for i, n in enumerate(DAY_NAMES)}, **{n.lower()[:3]: i for i, n in enumerate(DAY_NAMES)}}
_OFF = ("none", "off", "clear", "never", "default", "reset")


class AloneSettings:
    def __init__(self, core: CoreDatabase, *, db_path: str | Path, user_id: str, local: Callable[[datetime], datetime]) -> None:
        self._core, self._user, self._local = core, user_id, local
        self.hours = alone_hours_for(db_path)
        self.changed: Callable[[datetime], object] | None = None         # a task already planned for today moves into the new hours

    def set(self, days: dict[str, Hours | None], now: datetime, *, remove: bool = False) -> bool:
        """Writes these days (a date or a weekday digit); `remove` deletes them instead. True when anything changed."""
        before = self.hours.all()
        today = self._local(now).date().isoformat()
        after = {k: v for k, v in before.items() if len(k) == 1 or k >= today}         # a day that has passed says nothing any more
        for key, hours in days.items():
            if remove:
                after.pop(key, None)
            else:
                after[key] = hours
        wanted = {k: after.get(k, "gone") for k in days} != {k: before.get(k, "gone") for k in days}
        if not wanted:
            return False

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("DELETE FROM schedule_alone_hours")
            for key, hours in sorted(after.items()):
                tx.execute("INSERT INTO schedule_alone_hours (day, start_at, end_at, changed_at) VALUES (?, ?, ?, ?)",
                           (key, hours[0].strftime("%H:%M") if hours else None, hours[1].strftime("%H:%M") if hours else None, _iso(now)))
            write_event(tx, DomainEvent(event_type="schedule_settings.alone_hours_changed", source_module="schedule_settings", occurred_at=now,
                                        payload={"user_id": self._user, "days": sorted(days), "removed": remove}))

        apply_transition(self._core, write=write)
        self.hours._replace(after)
        decision("schedule", "The hours they are alone were changed.", days={k: f"{v[0]:%H:%M}-{v[1]:%H:%M}" if v else None for k, v in days.items()}, removed=remove)
        if self.changed is not None:
            try:
                self.changed(now)
            except Exception:
                logger.exception("Today's planned task could not be moved into the new hours; it stays where it was.")
        return True

    def listing(self) -> str:
        weekly = self.hours.weekly()
        today_rows = {k: v for k, v in self.hours.all().items() if len(k) > 1}
        if not weekly and not today_rows:
            return ("I don't know when you're alone, so tasks come in your free time. Tell me in your own words (\"I'm alone on weekdays from 9 to 3\"), "
                    "or with `schedule alone weekdays 9:00-15:00`.")
        lines = [f"{DAY_NAMES[d]}: {a:%H:%M}-{b:%H:%M}" for d, (a, b) in sorted(weekly.items())]
        lines += [f"{date.fromisoformat(k):%a %d %b}: {f'{v[0]:%H:%M}-{v[1]:%H:%M}' if v else 'not alone'}" for k, v in sorted(today_rows.items())]
        return ("You're alone:\n" + "\n".join(lines) + "\nOn those days the daily task comes only in that time. Change it: `schedule alone mon tue 9:00-15:00`, "
                "`schedule alone today until 14:00`, or `schedule alone none`.")

    def command(self, words: list[str], now: datetime) -> str:
        """What follows `schedule alone`."""
        if not words:
            return self.listing()
        here = self._local(now)
        if words[0] in _OFF and len(words) == 1:
            changed = self.set({k: None for k in self.hours.all()}, now, remove=True)
            return ("Done. " if changed else "") + self.listing()
        keys: list[str] = []
        i = 0
        while i < len(words) and (w := words[i].rstrip("s") if words[i].rstrip("s") in _DAYS else words[i]) in {*_DAYS, "weekdays", "weekday", "today", "tomorrow", "every", "everyday", "day", "daily", "weekend", "weekends", "and"}:
            if w in _DAYS:
                keys.append(str(_DAYS[w]))
            elif w.startswith("weekday"):
                keys += ["0", "1", "2", "3", "4"]
            elif w.startswith("weekend"):
                keys += ["5", "6"]
            elif w in ("everyday", "daily", "every"):
                keys += [str(d) for d in range(7)]
            elif w in ("today", "tomorrow"):
                keys.append((here.date() + timedelta(days=w == "tomorrow")).isoformat())
            i += 1
        rest = " ".join(words[i:])
        if keys and rest in _OFF:
            dated = {k: None for k in keys if len(k) > 1}
            changed = (self.set(dated, now) if dated else False) | (self.set({k: None for k in keys if len(k) == 1}, now, remove=True) if len(dated) < len(keys) else False)
            return ("Done. " if changed else "That's already set. ") + self.listing()
        m = _HOURS.match(rest)
        is_today = keys == [here.date().isoformat()]
        hours = read_hours(m.group("a"), m.group("b"), now=here.time().replace(second=0, microsecond=0, tzinfo=None) if is_today else None) if m else None
        if not keys or hours is None:
            return "Name the days and the time, for example `schedule alone weekdays 9:00-15:00` or `schedule alone today until 15:00`."
        changed = self.set({k: hours for k in keys}, now)
        return ("Done. " if changed else "That's already set. ") + self.listing()
