"""
infractions/excuses.py

Legitimate behaviour is never an Incident (philosophy 3.8, section 6): an Emergency Override, an approved exemption and a vacation each excuse everything that
overlaps them. Asked again right before an Incident is registered, so an excuse that appears after the detection still counts.

D195 (owner, 2026-12-12, yes): an exemption excuses a missed task only when it was still running in the task's last hour (`exemption_from`). Live, an exemption
that ended early in a workout's window excused the whole workout, and the reply said the time was covered.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso as _iso
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.infractions.excuses")

__all__ = ["Excuses"]


class Excuses:
    def __init__(self, core: CoreDatabase, *, on_vacation: Callable[[str, datetime, datetime], bool] | None = None) -> None:
        self._core = core
        self._on_vacation = on_vacation

    def reason(self, user_id: str, start: datetime, end: datetime, *, ignore_exemption: str | None = None,
               exemption_from: datetime | None = None) -> str | None:
        """Why `[start, end]` needs no judgment, or None. A failed read excuses: a doubt never counts against the wearer (2.12). An exemption
        counts only when it reaches `exemption_from` (D195); an emergency or a vacation anywhere in the window still does."""
        try:
            with self._core.transaction() as tx:
                emergency = tx.fetch_one("SELECT 1 FROM freeze_periods WHERE reason = 'emergency_override' AND started_at <= ? AND (ended_at IS NULL OR ended_at >= ?)",
                                         (_iso(end), _iso(start)))
                exemption = tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND decided_at IS NOT NULL AND decided_at <= ? AND kind != 'hygiene' AND status IN ('approved', 'ended') "
                                         "AND expires_at IS NOT NULL AND COALESCE(ended_at, expires_at) >= ? AND id != ?",
                                         (user_id, _iso(end), _iso(max(start, exemption_from) if exemption_from is not None else start), ignore_exemption or ""))
            if emergency is not None:
                return "emergency_override"
            if exemption is not None:
                return "exemption"
            if self._on_vacation is not None and self._on_vacation(user_id, start, end):
                return "vacation"
            return None
        except Exception:
            log_fallback(logger, "Whether an exemption, a vacation or an emergency covers it could not be read; it is not counted against them.")
            return "unreadable"
