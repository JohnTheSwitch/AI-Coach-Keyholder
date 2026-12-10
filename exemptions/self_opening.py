"""
exemptions/self_opening.py

D167 (owner, 2026-12-10, "Yes"): on the weekend another wearer may open their lock themselves in Chaster for their free partner release (D166), because the bot only
answers while its PC is on. Chaster does the timing: a hygiene opening is possible `regularity` seconds after the last one, so the waiting time is set to end at Saturday
00:00 in their own time. Numbers only; the extension guard (chaster_execution/extension_guard.py) writes and re-reads them, `ExemptionService.adopt_self_opening` recognises
the opening afterwards.

D169 (owner, 2026-12-10: "doing this every start of the weekend and returning it at the end"): the lock is set for it PREPARE before that Saturday, because the PC may be off
when the weekend starts, and goes back to WEEKDAY_SETTINGS once the weekend is over or its opening is used. The waiting time is not simply zero on the weekend: then the lock could
be opened again and again, and the agreement is once.

Nothing here opens, freezes or unlocks anything. Without the switch (`tenants partner-weekend`) the lock stays as it is.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from infrastructure.time_format import parse_iso

__all__ = ["wanted_settings", "LEAST_WAIT", "PREPARE", "WEEKDAY_SETTINGS"]

PREPARE = timedelta(days=2)               # two days on which the PC is normally on
WEEKDAY_SETTINGS = {"config": {"allowOnlyKeyholderToOpen": True, "openingTime": 900}, "regularity": 172800}       # 15 minutes, every 2 days, opened by the bot only

LEAST_WAIT = timedelta(hours=2)           # after an opening shortly before or during the weekend, so one use is not followed by another at once
SAME = timedelta(minutes=10)


def wanted_settings(extension, *, now: datetime, opens_at: datetime, hours: int, last_opening: datetime | None) -> dict | None:
    """What the hygiene opening must say so that the wearer can start it from `opens_at` on: {"config": {...}, "regularity": seconds}. None when the
    lock is open or does not say when its waiting time began (then the lock stays as it is). Earlier than PREPARE before `opens_at` only the bot opens it. The current
    waiting time is kept when it already ends at that moment."""
    if extension.opened_at is not None:
        return None
    if now < opens_at - PREPARE:
        return WEEKDAY_SETTINGS
    current = extension.regularity
    known = [t for t in (last_opening, _at(extension.created_at)) if t is not None]
    if extension.next_action_at and current is not None:
        base = parse_iso(extension.next_action_at) - timedelta(seconds=current)
    elif known:
        base = max(known)
    else:
        return None
    wait = max(opens_at - base, LEAST_WAIT)
    if current is not None and abs(timedelta(seconds=current) - wait) <= SAME:
        seconds = current
    else:
        seconds = int(wait.total_seconds()) + 1
    return {"config": {"allowOnlyKeyholderToOpen": False, "openingTime": hours * 3600}, "regularity": seconds}


def _at(value: str | None) -> datetime | None:
    try:
        return parse_iso(value) if value else None
    except (TypeError, ValueError):
        return None
