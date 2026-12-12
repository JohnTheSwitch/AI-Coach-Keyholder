"""
messaging/chaster_log.py

Owner, 2026-11-28: "Their chats are not forwarded to me, but they are logged, so I can use them to make the system better." A message that
arrives over Chaster, and the reply to it, are stored like a Discord DM: in that wearer's own `conversation_messages` (their own
database) and in logs/conversation.log. The channel column says `chaster:<conversation id>`. Best effort: logging never blocks a reply.
"""

from __future__ import annotations

import logging
from datetime import datetime

from database.models import ConversationMessage, MessageRole
from infrastructure.decision_log import conversation_log

logger = logging.getLogger("ai_coach_keyholder.messaging.chaster_log")

__all__ = ["log_chaster_exchange"]


def log_chaster_exchange(db, *, now: datetime, text: str, reply: str | None, conversation_id: str | None, message_id: str | None,
                          pictures: int = 0) -> None:
    channel = f"chaster:{conversation_id or '?'}"
    from application.secret_text import KEPT_INSTEAD, looks_like_secret
    kept = KEPT_INSTEAD if looks_like_secret(text) else (text or "")              # live, 2026-12-05: a pasted token was stored
    if pictures:                                                                  # D168: that a picture came, never the picture
        kept = f"[{pictures} picture{'s' if pictures > 1 else ''}] {kept}".strip()
    try:
        db.save_conversation_message(ConversationMessage(created_at=now, role=MessageRole.USER, content=kept,
                                                         discord_channel_id=channel, discord_message_id=str(message_id or "")))
        if reply:
            db.save_conversation_message(ConversationMessage(created_at=now, role=MessageRole.ASSISTANT, content=reply,
                                                             discord_channel_id=channel, discord_message_id="", from_model=None))
    except Exception:
        logger.exception("A Chaster exchange could not be logged; the reply went out anyway.")
    # D155 (2026-12-10): the texts too, as the first paragraph always said; before, only "a message came" was written. Never raises.
    conversation_log("In (Chaster).", kept)
    from application.models import more_follows
    conversation_log("Reply (Chaster)." if reply else "Held (Chaster): answered together with the next message." if more_follows.get() else "No reply (Chaster).", reply)
