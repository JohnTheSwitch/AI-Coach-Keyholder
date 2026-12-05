"""
system/his_install.py

The owner's own install. A few startup steps are one-off corrections or seeds he asked for about HIS days and HIS timetable (the 26-28 Nov
corrections, the 29 Nov self-report card, his school-day ends and weekend quiet hours, the timer to 0 on his newly picked-up locks). On
anyone else's computer (owner, 2026-12-05: "fully capable of either hosting another wearer or be hosted on another pc") they must never run:
another person would get his timetable, a card quoting a message he never wrote, or time removed from a lock he never agreed to.

Internal user ids are random per install (application/user_service.py), so his OWNER_USER_ID never occurs anywhere else; it is not a secret
(committed tests already carry it).
"""

from __future__ import annotations

__all__ = ["HIS_OWNER_USER_ID", "is_his_install"]

HIS_OWNER_USER_ID = "8f295e28-d129-45cd-9a90-2017f5d63318"


def is_his_install(owner_user_id: str | None) -> bool:
    return isinstance(owner_user_id, str) and owner_user_id.strip() == HIS_OWNER_USER_ID
