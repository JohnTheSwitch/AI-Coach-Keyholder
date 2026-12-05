"""
messaging/chaster_reply.py

D117 (owner, 2026-12-05: "make the chat through chaster work perfectly (if it needs to send chart and chaster doesn't support that, let it
send as a picture ...). I want multi wearer to be completely functional"). Chaster chat has no embeds, no buttons and no follow-up cards, so
one reply on Discord becomes one Chaster message here:

- the text of the reply and of its follow-ups, in order, with every embed field the text doesn't already say;
- every button of all of them as one list of numbered options (`TypedActions.offer`: the newest options replace the older ones, so a
  follow-up's buttons must not be offered separately or they would replace the first message's);
- the drawn cards (charts, task cards, milestones; `visuals.cards.render`, injected as `picture_for`) as pictures attached to the message.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from application.models import OutgoingMessage

logger = logging.getLogger("ai_coach_keyholder.messaging.chaster_reply")

__all__ = ["ChasterReply", "chaster_reply", "chaster_text", "pictures_of", "MAX_PICTURES"]

MAX_PICTURES = 4                     # our own cap per message; a reply has at most one or two cards


@dataclass(frozen=True)
class ChasterReply:
    text: str
    pictures: tuple[bytes, ...] = ()


def _flatten(out: OutgoingMessage) -> list[OutgoingMessage]:
    found = [out]
    for f in getattr(out, "followups", ()) or ():
        if isinstance(f, OutgoingMessage):
            found.extend(_flatten(f))
    return found


def chaster_text(text: str, embed) -> str:
    """The text plus the embed's fields that the text does not already say (Chaster shows no embed)."""
    text = (text or "").strip()
    extra = []
    for f in getattr(embed, "fields", ()) or ():
        name, value = str(getattr(f, "name", "") or "").strip(), str(getattr(f, "value", "") or "").strip()
        if value and value not in text:
            extra.append(f"{name}: {value}" if name else value)
    return "\n".join([text, *extra]) if extra else text


def pictures_of(embeds, picture_for: Callable[[dict], bytes | None] | None) -> tuple[bytes, ...]:
    """The drawn cards of these embeds, at most MAX_PICTURES. A card that cannot be drawn is left out."""
    if picture_for is None:
        return ()
    out: list[bytes] = []
    for embed in embeds:
        card = getattr(embed, "card", None) if embed is not None else None
        if not card or len(out) >= MAX_PICTURES:
            continue
        try:
            png = picture_for(card)
        except Exception:
            logger.exception("A card could not be drawn for Chaster chat; the text still goes.")
            png = None
        if png:
            out.append(png)
    return tuple(out)


def chaster_reply(out: OutgoingMessage | None, *, typed, user_id: str, now: datetime,
                  picture_for: Callable[[dict], bytes | None] | None = None) -> ChasterReply | None:
    """One Chaster message for a reply and its follow-ups; None when there is nothing to say."""
    if out is None:
        return None
    messages = _flatten(out)
    texts = [t for t in (chaster_text(m.text, m.embed) for m in messages) if t]
    if not texts:
        return None
    actions, seen = [], set()
    for m in messages:
        for a in m.actions or ():
            if a.action_id and a.action_id not in seen:
                seen.add(a.action_id)
                actions.append(a)
    text = typed.offer(user_id, "\n\n".join(texts), tuple(actions), now)
    return ChasterReply(text=text, pictures=pictures_of([m.embed for m in messages], picture_for))
