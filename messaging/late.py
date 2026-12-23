"""
messaging/late.py

D171 (found 2026-12-10 before the first night with the PC off): a Chaster message sent while the bot was offline. As on Discord (2026-11-10), it is handled at the time it
was SENT, so an answer before its deadline still counts. One thing is never done late: opening a lock. The wearer asked hours ago and may be asleep or out now, and a relock
they don't know about would be late. They are told, and ask again if they still need it.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from messaging.models import UnifiedMessage

__all__ = ["LATE_AFTER", "moment_of", "too_late_to_open", "NOT_OPENED", "SENT_OFFLINE"]

LATE_AFTER = timedelta(minutes=5)          # a poll round takes about a minute, an answer in front of it a little longer
SENT_OFFLINE = "(You sent this while I was offline.)"   # no longer sent (owner, 2026-12-12); kept for older tests' imports
NOT_OPENED = "You asked for this a while ago, so I didn't open anything. If you still need it, tell me again."
_STILL_RIGHT = ("exemption:end:", "exemption:hcancel:")      # "I'm back" and "No, leave it"


def moment_of(message: UnifiedMessage, now: datetime) -> tuple[datetime, bool]:
    """(the time the message is handled at, whether it was sent while the bot was offline)."""
    late = message.sent_at is not None and now - message.sent_at > LATE_AFTER
    return (message.sent_at, True) if late else (now, False)


def too_late_to_open(action_id: str) -> bool:
    """A typed option that could open a lock."""
    return action_id.startswith("release:") or action_id.startswith("exemption:") and not action_id.startswith(_STILL_RIGHT)
