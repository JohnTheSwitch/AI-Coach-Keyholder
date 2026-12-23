"""
schedule_settings/service.py

Per-day end of the school/work day (owner, 2026-11-25: "Per day end times, round it to 3 and 5 pm"). One WORKDAY_END for every weekday did
not fit his timetable (home at 15:00 on Mon/Thu/Fri, at 17:00 on Tue/Wed), so a weekday can have its own end. The wearer changes it in the
DM, with no `.env` edit:

    schedule                         what is set
    schedule mon thu fri 15:00       those days end at 15:00
    schedule tue wed default         back to WORKDAY_END
    schedule holidays 23.12. 3.1.    school holidays, first and last free day (D281); `none` removes them

Table `schedule_work_ends` (migration 095), written only here; event `schedule_settings.work_end_changed`. The windows read the ends through
`work_ends_for(db_path)`: one shared, in-memory map per database, loaded once and updated by the command, so a change applies at once,
without a restart, everywhere a `WindowConfig` is used (`schedule_windows.windows.WindowConfig.end_of_work`). A day with no row uses
WORKDAY_END. Weekends and public holidays have no work time, so they cannot be set.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from time import monotonic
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

__all__ = ["WorkEnds", "work_ends_for", "quiet_ends_for", "WeekDays", "week_days_for", "WEEK_KINDS", "ScheduleSettings", "DAYS",
           "WEEKEND_WAKE_LATEST", "DaysOff", "days_off_for", "add_holidays"]

WEEKEND_WAKE_LATEST = time(12, 0)       # a weekend morning is quiet until at most noon

DAYS = ("mon", "tue", "wed", "thu", "fri")
_DAY_WORDS = {"mon": 0, "monday": 0, "po": 0, "tue": 1, "tuesday": 1, "ut": 1, "út": 1, "wed": 2, "wednesday": 2, "st": 2,
              "thu": 3, "thursday": 3, "ct": 3, "čt": 3, "fri": 4, "friday": 4, "pa": 4, "pá": 4,
              "weekdays": -1, "all": -1}
_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


class WorkEnds:
    """weekday (0 = Monday) -> the end of that day's work time; a missing day uses WORKDAY_END."""

    def __init__(self, ends: dict[int, time] | None = None) -> None:
        self._ends = dict(ends or {})
        self._lock = threading.Lock()

    def get(self, weekday: int) -> time | None:
        with self._lock:
            return self._ends.get(weekday)

    def all(self) -> dict[int, time]:
        with self._lock:
            return dict(self._ends)

    def _set(self, weekday: int, end: time | None) -> None:
        with self._lock:
            if end is None:
                self._ends.pop(weekday, None)
            else:
                self._ends[weekday] = end


class WeekDays:
    """D151: the live set of weekdays (0 = Monday) of one week setting. It behaves like the frozenset it replaced (`in`, truth, iteration),
    and the `schedule` command updates it in place, so ObedienceTasks and ExemptionService see a change at once."""

    def __init__(self, days=()) -> None:
        self._days = frozenset(int(d) for d in days)
        self._lock = threading.Lock()

    def all(self) -> frozenset[int]:
        with self._lock:
            return self._days

    def __contains__(self, weekday: object) -> bool:
        return weekday in self.all()

    def __bool__(self) -> bool:
        return bool(self.all())

    def __iter__(self):
        return iter(sorted(self.all()))

    def __len__(self) -> int:
        return len(self.all())

    def __eq__(self, other: object) -> bool:
        return self.all() == (other.all() if isinstance(other, WeekDays) else other)

    __hash__ = None

    def _replace(self, days) -> None:
        with self._lock:
            self._days = frozenset(int(d) for d in days)


# D151 (owner, 2026-12-08: "Yes for both"): the wearer's week settings. Adding a PE day or a task-free day makes the week easier, so while
# locked it waits 24 hours like any switch-off; an optional day only adds a task, so it applies at once.
WEEK_KINDS: dict[str, tuple[str, str, bool]] = {
    # kind: (words in the command, what it is, adding a day waits while locked)
    "pe": ("pe", "PE days (a school exemption of a day or less is approved on them)", True),
    "no_task": ("no task", "days without the daily task", True),
    "optional": ("optional", "days with an optional erotic task", False),
}
_WEEK_DAY_WORDS = {**{k: v for k, v in _DAY_WORDS.items() if v >= 0}, "sat": 5, "saturday": 5, "so": 5, "sun": 6, "sunday": 6, "ne": 6}
_ALL_NAMES = _NAMES + ("Saturday", "Sunday")

LONGEST_HOLIDAY = timedelta(days=100)
_READ_AGAIN = 60.0                      # seconds: holidays set from the command line reach the running bot this way


class DaysOff:
    """D281: `day in days_off` for the school holidays of one database; read again every minute."""

    def __init__(self, read: Callable[[], tuple[tuple[date, date], ...]]) -> None:
        self._read, self._lock = read, threading.Lock()
        self._at, self._spans = float("-inf"), ()

    def spans(self, *, fresh: bool = False) -> tuple[tuple[date, date], ...]:
        with self._lock:
            if fresh or monotonic() - self._at >= _READ_AGAIN:
                self._spans, self._at = self._read(), monotonic()
            return self._spans

    def __contains__(self, day: object) -> bool:
        return isinstance(day, date) and any(first <= day <= last for first, last in self.spans())


def _read_holidays(db_path: str) -> tuple[tuple[date, date], ...]:
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT first_day, last_day FROM schedule_holidays ORDER BY first_day").fetchall()
        finally:
            conn.close()
        return tuple((date.fromisoformat(a), date.fromisoformat(b)) for a, b in rows)
    except Exception as exc:
        if Path(db_path).exists() and "no such table" not in str(exc):
            log_fallback(logger, "The school holidays could not be read; usual days are used.")
        return ()


_SHARED_OFF: dict[str, DaysOff] = {}
_SHARED: dict[str, WorkEnds] = {}
_SHARED_WEEK: dict[tuple[str, str], WeekDays] = {}
_SHARED_QUIET: dict[str, WorkEnds] = {}
_SHARED_LOCK = threading.Lock()


def _read(db_path: str, query: str = "SELECT weekday, work_end FROM schedule_work_ends") -> dict[int, time]:
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:                                            # `with` would only commit; the file must be let go (tenant archival moves it)
            rows = conn.execute(query).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        if Path(db_path).exists() and "no such table" not in str(exc):
            log_fallback(logger, "The stored work ends could not be read; the usual end of work is used.")
        return {}                                   # no database or table yet: WORKDAY_END everywhere
    out: dict[int, time] = {}
    for weekday, end in rows:
        try:
            hh, mm = str(end).split(":")
            out[int(weekday)] = time(int(hh), int(mm))
        except (ValueError, TypeError):
            logger.warning("A stored work end could not be read; that day uses WORKDAY_END.")
    return out


def work_ends_for(db_path: str | Path) -> WorkEnds:
    """The shared map for this database (loaded on first use)."""
    key = str(Path(db_path).resolve())
    with _SHARED_LOCK:
        ends = _SHARED.get(key)
        if ends is None:
            ends = _SHARED[key] = WorkEnds(_read(key))
        return ends


def week_days_for(db_path: str | Path, kind: str) -> WeekDays:
    """D151: the shared live set of one week setting for this database (loaded on first use; empty without the table)."""
    if kind not in WEEK_KINDS:
        raise ValueError(f"unknown week setting {kind!r}")
    key = (str(Path(db_path).resolve()), kind)
    with _SHARED_LOCK:
        days = _SHARED_WEEK.get(key)
        if days is None:
            days = _SHARED_WEEK[key] = WeekDays(_read_week(key[0], kind))
        return days


def _read_week(db_path: str, kind: str) -> frozenset[int]:
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute("SELECT weekday FROM schedule_week_days WHERE kind = ? AND is_on = 1", (kind,)).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        if Path(db_path).exists() and "no such table" not in str(exc):
            log_fallback(logger, "The stored week days could not be read; none are used.")
        return frozenset()                          # no database or table yet: no such days
    return frozenset(int(r[0]) for r in rows if 0 <= int(r[0]) <= 6)


def _day_list(days) -> str:
    names = [_ALL_NAMES[d] for d in sorted(days)]
    if not names:
        return "none"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def quiet_ends_for(db_path: str | Path) -> WorkEnds:
    """Owner, 2026-11-28: the shared map weekday (5 = Saturday, 6 = Sunday) -> the end of that morning's quiet hours."""
    key = str(Path(db_path).resolve())
    with _SHARED_LOCK:
        ends = _SHARED_QUIET.get(key)
        if ends is None:
            ends = _SHARED_QUIET[key] = WorkEnds(_read(key, "SELECT weekday, quiet_end FROM schedule_quiet_ends"))
        return ends


def days_off_for(db_path: str | Path) -> DaysOff:
    """D281: the shared live school holidays of this database."""
    key = str(Path(db_path).resolve())
    with _SHARED_LOCK:
        if key not in _SHARED_OFF:
            _SHARED_OFF[key] = DaysOff(lambda k=key: _read_holidays(k))
        return _SHARED_OFF[key]


def add_holidays(core: CoreDatabase, *, user_id: str, first: date, last: date, now: datetime) -> None:
    """One span of free days; spans it overlaps become one with it."""
    def write(tx: Transaction, _s: object) -> None:
        a, b = first.isoformat(), last.isoformat()
        for row in tx.fetch_all("SELECT first_day, last_day FROM schedule_holidays WHERE first_day <= ? AND last_day >= ?", (b, a)):
            a, b = min(a, row["first_day"]), max(b, row["last_day"])
            tx.execute("DELETE FROM schedule_holidays WHERE first_day = ?", (row["first_day"],))
        tx.execute("INSERT INTO schedule_holidays (first_day, last_day, created_at) VALUES (?, ?, ?)", (a, b, _iso(now)))
        write_event(tx, DomainEvent(event_type="schedule_settings.holidays_changed", source_module="schedule_settings", occurred_at=now,
                                    payload={"user_id": user_id, "first_day": a, "last_day": b}))

    apply_transition(core, write=write)
    decision("schedule", "School holidays were set.", first_day=first.isoformat(), last_day=last.isoformat())


def _parse_day(word: str, after: date) -> date | None:
    """2026-12-23, 23.12.2026, or 23.12. (the next one from `after` on)."""
    try:
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", word):
            return date(*map(int, word.split("-")))
        if (m := re.fullmatch(r"(\d{1,2})[./](\d{1,2})[./]?(\d{4})?", word)) is None:
            return None
        day, month, year = int(m[1]), int(m[2]), m[3]
        if year:
            return date(int(year), month, day)
        found = date(after.year, month, day)
        return found if found >= after else date(after.year + 1, month, day)
    except ValueError:
        return None


def _day(d: date) -> str:
    return f"{d.day} {d.strftime('%b %Y')}"


def _week_kind(words: list[str]) -> tuple[str, list[str]] | None:
    """D151: (kind, the rest) for `pe ...`, `no task ...` / `notask ...`, `optional ...`; None for a day-end change."""
    if not words:
        return None
    if words[0] in ("pe", "tv", "tělocvik", "telocvik"):
        return "pe", words[1:]
    if words[:2] == ["no", "task"] or words[:2] == ["no", "tasks"]:
        return "no_task", words[2:]
    if words[0] in ("notask", "no-task", "task-free", "taskfree"):
        return "no_task", words[1:]
    if words[0] in ("optional", "volitelne", "volitelné"):
        return "optional", words[1:]
    return None


def _parse_time(word: str) -> time | None:
    word = word.strip().lower().replace(".", ":")
    pm = word.endswith("pm")
    word = word.removesuffix("pm").removesuffix("am").strip()
    try:
        if ":" in word:
            hh, mm = word.split(":")
            t = time(int(hh), int(mm))
        else:
            t = time(int(word), 0)
    except ValueError:
        return None
    if pm and t.hour < 12:
        t = t.replace(hour=t.hour + 12)
    return t


class ScheduleSettings:
    def __init__(self, core: CoreDatabase, *, db_path: str | Path, user_id: str, default_end: time, valid: Callable[[time], str | None]) -> None:
        """`valid(end)`: None when `end` fits the day's layout (after the work start, room before quiet hours), else why not."""
        self._core, self._user, self._default, self._valid = core, user_id, default_end, valid
        self.ends = work_ends_for(db_path)
        self.quiet = quiet_ends_for(db_path)          # owner, 2026-11-28: weekend mornings quiet until his wake time
        self.days_off = days_off_for(db_path)         # D281: school holidays
        self.today: Callable[[datetime], date] = lambda now: now.date()
        self.week = {kind: week_days_for(db_path, kind) for kind in WEEK_KINDS}     # D151: PE, no-task and optional days
        # Owner, 2026-11-25 ("make it wait 24 hours"): `(user_id, key, now) -> reply | None` (opt_outs.request_off): a change that ends a
        # day EARLIER waits 24 hours while locked; None means it applies at once. A later end (less free time) is always at once.
        self.request_change: Callable[[str, str, datetime], str | None] | None = None
        self.alone = None                             # D161: schedule_settings.alone.AloneSettings (another wearer), for `schedule alone ...`

    def listing(self) -> str:
        ends = self.ends.all()
        lines = [f"{_NAMES[d]}: {ends[d].strftime('%H:%M') if d in ends else self._default.strftime('%H:%M') + ' (default)'}" for d in range(5)]
        wake = self.quiet.all()
        weekend = ("Weekend mornings are quiet until " + " / ".join(f"{('Saturday', 'Sunday')[d - 5]} {wake[d].strftime('%H:%M')}" for d in sorted(wake))
                   + ".\n") if wake else ""
        return ("Your school/work day ends:\n" + "\n".join(lines) + "\nWeekends and public holidays are free outside quiet hours.\n" + weekend + self._holidays_line() +
                "Change it: `schedule mon thu fri 15:00`, or `schedule tue default`.\n\n" + self.week_listing())

    def _holidays_line(self) -> str:
        spans = self.days_off.spans()
        return ("School holidays (free days): " + ", ".join(f"{_day(a)} to {_day(b)}" for a, b in spans) + ".\n") if spans else ""

    def _holidays_command(self, words: list[str], now: datetime) -> str:
        """D281: free weekdays. More free time waits 24 hours while locked, like every change that makes the week easier."""
        how = "Send the first and the last free day: `schedule holidays 23.12. 3.1.`, or `schedule holidays none`."
        today = self.today(now)
        if words in (["none"], ["off"], ["clear"]):
            apply_transition(self._core, write=lambda tx, _s: tx.execute("DELETE FROM schedule_holidays WHERE last_day >= ?", (today.isoformat(),)))
            self.days_off.spans(fresh=True)
            decision("schedule", "The school holidays were removed.")
            return "Done. No school holidays are set."
        if len(words) != 2:
            return (self._holidays_line() or "No school holidays are set.\n") + how
        first = _parse_day(words[0], today)
        last = _parse_day(words[1], first or today)
        if first is None or last is None or last < max(first, today) or last - first > LONGEST_HOLIDAY:
            return "I couldn't read those days. " + how
        change = f"holidays:{first.isoformat()}:{last.isoformat()}"
        waiting = self.request_change(self._user, f"schedule:{change}", now) if self.request_change is not None else None
        return waiting if waiting is not None else self.apply_change(self._user, change, now)

    def week_listing(self) -> str:
        """D151: the week settings, one line each."""
        lines = [f"{about[0].upper()}{about[1:]}: {_day_list(self.week[kind].all())}." for kind, (_w, about, _wait) in WEEK_KINDS.items()]
        return ("Your week:\n" + "\n".join(lines) +
                "\nChange it: `schedule pe wed fri`, `schedule no task tue`, `schedule optional mon thu` (or `none`).")

    def command(self, user_id: str, text: str, now: datetime) -> str | None:
        """`schedule ...`; None for any other message."""
        words = " ".join((text or "").lower().replace(",", " ").split()).split()
        if user_id != self._user or not words or words[0] not in ("schedule", "rozvrh"):
            return None
        if len(words) == 1:
            return self.listing()
        if self.alone is not None and words[1] == "alone":
            return self.alone.command(words[2:], now)
        if words[1] in ("holidays", "holiday", "prazdniny", "prázdniny"):
            return self._holidays_command([w for w in words[2:] if w not in ("from", "to", "until", "-")], now)
        week = _week_kind(words[1:])
        if week is not None:
            return self._week_command(user_id, week[0], week[1], now)
        days: list[int] = []
        for w in words[1:-1]:
            if w not in _DAY_WORDS:
                return f"I don't know the day \"{w}\". Use mon, tue, wed, thu, fri (or weekdays)."
            days.extend(range(5) if _DAY_WORDS[w] < 0 else [_DAY_WORDS[w]])
        if not days:
            return "Name the days and the time, for example `schedule mon thu fri 15:00`."
        last = words[-1]
        end = None if last in ("default", "reset") else _parse_time(last)
        if end is None and last not in ("default", "reset"):
            return f"I couldn't read the time \"{last}\". Use HH:MM, for example 15:00."
        if end is not None and (why := self._valid(end)) is not None:
            return why
        days = sorted(set(days))
        new_end = end or self._default
        earlier = [d for d in days if new_end < (self.ends.get(d) or self._default)]
        later = [d for d in days if d not in earlier]
        replies = []
        if earlier and self.request_change is not None:
            waiting = self.request_change(user_id, f"schedule:{','.join(map(str, earlier))}={end.strftime('%H:%M') if end else 'default'}", now)
            if waiting is not None:
                replies.append(waiting)
            else:
                later = sorted(later + earlier)
        else:
            later = sorted(later + earlier)
        changed = self._write(later, end, now) if later else []
        if changed:
            replies.insert(0, "Done.")
        if not replies:
            return "That's already set.\n" + self.listing()
        return "\n".join(replies) + "\n" + self.listing()

    @staticmethod
    def describe(change: str) -> str:
        """`0,3=14:00` -> "Monday and Thursday's school day to end at 14:00" (for opt_outs); D151: `week:pe:4` -> "Friday as a PE day"."""
        if change.startswith("holidays:"):
            first, last = (date.fromisoformat(d) for d in change.split(":")[1:3])
            return f"school holidays from {_day(first)} to {_day(last)}"
        if change.startswith("week:"):
            _w, kind, days = (change.split(":", 2) + ["", ""])[:3]
            picked = [int(d) for d in days.split(",") if d.strip().isdigit() and int(d) <= 6]
            what = {"pe": "a PE day", "no_task": "a day without the daily task", "optional": "an optional-task day"}.get(kind, "a day")
            plural = {"pe": "PE days", "no_task": "days without the daily task", "optional": "optional-task days"}.get(kind, "days")
            return f"{_day_list(picked)} as {what if len(picked) == 1 else plural}"
        days, _, value = change.partition("=")
        names = [_NAMES[int(d)] for d in days.split(",") if d.strip().isdigit() and int(d) < 5]
        who = " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]
        return f"{who}'s school day to end {'at your default time' if value == 'default' else 'at ' + value}"

    def apply_change(self, user_id: str, change: str, now: datetime) -> str:
        """A waiting change he confirmed after 24 hours (opt_outs)."""
        if change.startswith("holidays:") and user_id == self._user:
            first, last = (date.fromisoformat(d) for d in change.split(":")[1:3])
            add_holidays(self._core, user_id=user_id, first=first, last=last, now=now)
            self.days_off.spans(fresh=True)
            return f"Done. Your weekdays from {_day(first)} to {_day(last)} count as free days."
        if change.startswith("week:"):
            _w, kind, days = (change.split(":", 2) + ["", ""])[:3]
            picked = {int(d) for d in days.split(",") if d.strip().isdigit() and int(d) <= 6}
            if user_id != self._user or kind not in WEEK_KINDS or not picked:
                return "That change couldn't be read; nothing changed."
            self._write_week(kind, self.week[kind].all() | picked, now)
            return "Done.\n" + self.week_listing()
        days, _, value = change.partition("=")
        end = None if value == "default" else _parse_time(value)
        picked = [int(d) for d in days.split(",") if d.strip().isdigit() and int(d) < 5]
        if user_id != self._user or not picked or (end is None and value != "default"):
            return "That change couldn't be read; nothing changed."
        if end is not None and (why := self._valid(end)) is not None:
            return why
        self._write(picked, end, now)
        return "Done.\n" + self.listing()

    def seed(self, ends: dict[int, time], now: datetime) -> list[int]:
        """Days with no row yet get these ends (his own choice is never overwritten). Returns the days set now."""
        missing = set(range(5)) - set(self.ends.all())
        done: list[int] = []
        for end in sorted(set(ends.values())):
            done += self._write(sorted(d for d, e in ends.items() if e == end and d in missing), end, now)
        return done

    def seed_quiet(self, ends: dict[int, time], now: datetime) -> list[int]:
        """Owner, 2026-11-28 ("quiet until 10:00"): Saturday/Sunday with no row yet get these wake times. Returns the days set now."""
        done: list[int] = []

        def write(tx: Transaction, _s: object) -> list[int]:
            for d, end in sorted(ends.items()):
                if d not in (5, 6) or not (time(0, 0) < end <= WEEKEND_WAKE_LATEST):
                    continue
                if tx.fetch_one("SELECT 1 FROM schedule_quiet_ends WHERE weekday = ?", (d,)):
                    continue
                tx.execute("INSERT INTO schedule_quiet_ends (weekday, quiet_end, changed_at) VALUES (?, ?, ?)", (d, end.strftime("%H:%M"), _iso(now)))
                write_event(tx, DomainEvent(event_type="schedule_settings.quiet_end_changed", source_module="schedule_settings", occurred_at=now,
                                            payload={"user_id": self._user, "weekday": d, "quiet_end": end.strftime("%H:%M"), "previous": None}))
                done.append(d)
            return done

        apply_transition(self._core, write=write)
        for d in done:
            self.quiet._set(d, ends[d])
        if done:
            decision("schedule", "Weekend mornings are quiet until his wake time.", days=done)
        return done

    # ------------------------------------------------------------------ D151: the week settings

    def _week_command(self, user_id: str, kind: str, rest: list[str], now: datetime) -> str:
        _w, about, waits = WEEK_KINDS[kind]
        if not rest:
            return f"{about[0].upper()}{about[1:]}: {_day_list(self.week[kind].all())}.\nChange it: `schedule {_w} mon thu`, or `schedule {_w} none`."
        wanted: set[int] = set()
        if rest not in (["none"], ["off"], ["clear"], ["zadne"], ["žádné"]):
            for w in rest:
                if w not in _WEEK_DAY_WORDS:
                    return f"I don't know the day \"{w}\". Use mon, tue, wed, thu, fri, sat, sun (or `none`)."
                wanted.add(_WEEK_DAY_WORDS[w])
        current = self.week[kind].all()
        added = wanted - current
        replies: list[str] = []
        now_set = set(wanted)
        if waits and added and self.request_change is not None:
            waiting = self.request_change(user_id, f"schedule:week:{kind}:{','.join(map(str, sorted(added)))}", now)
            if waiting is not None:
                replies.append(waiting)
                now_set -= added
        changed = self._write_week(kind, now_set, now) if frozenset(now_set) != current else False
        if changed:
            replies.insert(0, "Done.")
        if not replies:
            return "That's already set.\n" + self.week_listing()
        return "\n".join(replies) + "\n" + self.week_listing()

    def seed_week(self, settings: dict[str, set[int]], now: datetime) -> list[tuple[str, int]]:
        """D151: days that have never been set get these (his own install). A day he switched off keeps its row (is_on 0), so a seed never
        brings it back. Returns the (kind, weekday) pairs set now."""
        done: list[tuple[str, int]] = []

        def write(tx: Transaction, _s: object) -> list[tuple[str, int]]:
            for kind, days in sorted(settings.items()):
                if kind not in WEEK_KINDS:
                    continue
                for d in sorted(days):
                    if not 0 <= d <= 6 or tx.fetch_one("SELECT 1 FROM schedule_week_days WHERE kind = ? AND weekday = ?", (kind, d)):
                        continue
                    tx.execute("INSERT INTO schedule_week_days (kind, weekday, is_on, changed_at) VALUES (?, ?, 1, ?)", (kind, d, _iso(now)))
                    write_event(tx, DomainEvent(event_type="schedule_settings.week_day_changed", source_module="schedule_settings", occurred_at=now,
                                                payload={"user_id": self._user, "kind": kind, "weekday": d, "is_on": True, "seeded": True}))
                    done.append((kind, d))
            return done

        apply_transition(self._core, write=write)
        for kind in {k for k, _d in done}:
            self.week[kind]._replace(self.week[kind].all() | {d for k, d in done if k == kind})
        if done:
            decision("schedule", "Week settings seeded.", days=[f"{k}:{d}" for k, d in done])
        return done

    def _write_week(self, kind: str, days, now: datetime) -> bool:
        wanted = frozenset(days)
        changed: list[tuple[int, bool]] = []

        def write(tx: Transaction, _s: object) -> list[tuple[int, bool]]:
            on_now = {int(r["weekday"]) for r in tx.fetch_all("SELECT weekday FROM schedule_week_days WHERE kind = ? AND is_on = 1", (kind,))}
            for d in range(7):
                on = d in wanted
                if on == (d in on_now):
                    continue
                tx.execute("INSERT INTO schedule_week_days (kind, weekday, is_on, changed_at) VALUES (?, ?, ?, ?) ON CONFLICT (kind, weekday) "
                           "DO UPDATE SET is_on = excluded.is_on, changed_at = excluded.changed_at", (kind, d, int(on), _iso(now)))
                write_event(tx, DomainEvent(event_type="schedule_settings.week_day_changed", source_module="schedule_settings", occurred_at=now,
                                            payload={"user_id": self._user, "kind": kind, "weekday": d, "is_on": on, "seeded": False}))
                changed.append((d, on))
            return changed

        apply_transition(self._core, write=write)
        if changed:
            self.week[kind]._replace(wanted)
            decision("schedule", "A week setting was changed.", kind=kind, days=[_ALL_NAMES[d] for d in sorted(wanted)])
        return bool(changed)

    def _write(self, days: list[int], end: time | None, now: datetime) -> list[int]:
        changed: list[int] = []

        def write(tx: Transaction, _s: object) -> list[int]:
            for d in days:
                old = tx.fetch_one("SELECT work_end FROM schedule_work_ends WHERE weekday = ?", (d,))
                new = end.strftime("%H:%M") if end is not None else None
                if (old["work_end"] if old else None) == new:
                    continue
                if new is None:
                    tx.execute("DELETE FROM schedule_work_ends WHERE weekday = ?", (d,))
                else:
                    tx.execute("INSERT INTO schedule_work_ends (weekday, work_end, changed_at) VALUES (?, ?, ?) ON CONFLICT (weekday) DO UPDATE "
                               "SET work_end = excluded.work_end, changed_at = excluded.changed_at", (d, new, _iso(now)))
                write_event(tx, DomainEvent(event_type="schedule_settings.work_end_changed", source_module="schedule_settings", occurred_at=now,
                                            payload={"user_id": self._user, "weekday": d, "work_end": new,
                                                     "previous": old["work_end"] if old else None}))
                changed.append(d)
            return changed

        apply_transition(self._core, write=write)
        for d in changed:
            self.ends._set(d, end)
        if changed:
            decision("schedule", "The end of the school/work day was changed.", days=[DAYS[d] for d in changed],
                     work_end=end.strftime("%H:%M") if end else "default")
        return changed
