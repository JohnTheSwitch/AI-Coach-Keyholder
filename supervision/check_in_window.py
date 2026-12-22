"""
supervision/check_in_window.py

D187 (owner, 2026-12-12: "Yes, that is a brilliant idea"). A wearer's own hours for their check-ins, in their local time. Found 2026-12-12: another wearer's evening
check-in went out at a time they had said they were busy, and the PC was off soon after. With a window set, every regular
check-in of the day is planned inside it; without one, nothing changes.

Owns `check_in_windows` (migration 127). Set by Claude (`python -m cli check-in-window`), on the owner's word.
"""

from __future__ import annotations

import sqlite3
import time as _time
from datetime import datetime, time
from pathlib import Path

from infrastructure.database import Database as CoreDatabase, Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso

__all__ = ["get_check_in_window", "OwnHoursEnds", "set_check_in_window", "MIN_MINUTES"]

MIN_MINUTES = 60                        # shorter than this leaves no room for a check-in and its answer


def get_check_in_window(core: CoreDatabase, user_id: str) -> tuple[time, time] | None:
    """Read-only: (from, to) in the wearer's local time, or None."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT starts, ends FROM check_in_windows WHERE user_id = ?", (user_id,))
    return None if row is None else (time.fromisoformat(row["starts"]), time.fromisoformat(row["ends"]))


class OwnHoursEnds:
    """D269 (live, 2026-12-15..22: another wearer's releases were drawn for hours the bot was off, so on workdays each one moved a day further
    every morning). A `work_ends` map for the release engine only: on a workday their release time starts with their own hours, when those are
    set and start earlier. `until()` is the end of those hours. Read on its own read-only connection (it is asked inside transactions) and kept
    for a minute."""

    def __init__(self, db_path, user_id: str, base=None, *, usual_end: time) -> None:
        self._db_path, self._user, self._base, self._usual = str(db_path), user_id, base, usual_end
        self._read_at: float | None = None
        self._own: tuple[time, time] | None = None

    def own(self) -> tuple[time, time] | None:
        at = _time.monotonic()
        if self._read_at is None or at - self._read_at > 60:
            self._own, self._read_at = self._read(), at
        return self._own

    def _read(self) -> tuple[time, time] | None:
        try:
            conn = sqlite3.connect(Path(self._db_path).resolve().as_uri() + "?mode=ro", uri=True)
            try:
                row = conn.execute("SELECT starts, ends FROM check_in_windows WHERE user_id = ?", (self._user,)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            return None                                     # no table or unreadable: the usual hours
        return None if row is None else (time.fromisoformat(row[0]), time.fromisoformat(row[1]))

    def get(self, weekday: int) -> time | None:
        base = self._base.get(weekday) if self._base is not None else None
        own = self.own()
        return own[0] if own is not None and own[0] < (base or self._usual) else base

    def until(self) -> time | None:
        own = self.own()
        return own[1] if own is not None else None


def set_check_in_window(core: CoreDatabase, user_id: str, starts: time | None, ends: time | None, *, reason: str, now: datetime) -> bool:
    """Sets the window, or clears it with (None, None). Refuses one shorter than MIN_MINUTES or that runs past midnight."""
    if (starts is None) != (ends is None):
        raise ValueError("Give both times, or neither to clear the window.")
    if starts is not None and (ends.hour * 60 + ends.minute) - (starts.hour * 60 + starts.minute) < MIN_MINUTES:
        raise ValueError(f"The window must be at least {MIN_MINUTES} minutes and end on the same day.")

    def write(tx: Transaction, _s: object) -> bool:
        if starts is None:
            done = tx.execute("DELETE FROM check_in_windows WHERE user_id = ?", (user_id,)).rowcount
        else:
            done = tx.execute("INSERT INTO check_in_windows (user_id, starts, ends, reason, set_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(user_id) DO UPDATE SET "
                              "starts = excluded.starts, ends = excluded.ends, reason = excluded.reason, set_at = excluded.set_at",
                              (user_id, starts.strftime("%H:%M"), ends.strftime("%H:%M"), reason, _iso(now))).rowcount
        write_event(tx, DomainEvent(event_type="check_in.window_set", source_module="supervision", occurred_at=now,
                                    payload={"starts": starts.strftime("%H:%M") if starts else None, "ends": ends.strftime("%H:%M") if ends else None}))
        return bool(done)

    done = bool(apply_transition(core, write=write))
    decision("check_ins", "Their check-in hours were set." if starts else "Their own check-in hours were removed.", reason=reason)
    return done
