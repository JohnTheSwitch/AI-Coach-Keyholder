"""
notifications/delivery.py

The one channel decision for proactive messages. A plain notice follows the user's stored channel preference through `MessageRouter`, Chaster chat included.
Since 2026-11-28 a user who reads notices in Chaster chat gets them all there, buttons as numbered answers (`typed`), cards as pictures (D117).

The channel objects are injected, so this module imports no Discord type (`embed_for` and `view_for` turn the neutral specs into the channel's own).

Owner, 2026-11-17 ("I want all of these"): with `style_for` (visuals/style.py), a notice of a known kind is sent as a coloured card when it goes to
Discord anyway: one that already goes there (buttons or an embed), or a plain one whose user reads notices on Discord. A plain notice for a
user who reads them in Chaster chat stays plain text there; the card never moves a message to another channel. `rich_for(spec, heading)`
builds the channel's card with its drawn picture.

D117 (owner, 2026-12-05: "if it needs to send chart and chaster doesn't support that, let it send as a picture"): a notice for a user who
reads them in Chaster chat carries the same drawn card as on Discord (the notice's own card, or the card of its kind from `style_for`) as a
picture (`picture_for`, visuals.cards.render), and the embed's fields as text lines.
"""

from __future__ import annotations

import logging
from typing import Callable

from messaging.discord_adapter import DmOutcome
from messaging.models import ChannelType
from notifications.queue import DeliveryResult, Notification
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.notifications.delivery")

__all__ = ["NotificationDelivery"]

_RESULT = {DmOutcome.DELIVERED: DeliveryResult.DELIVERED, DmOutcome.UNDELIVERABLE: DeliveryResult.UNDELIVERABLE, DmOutcome.UNKNOWN: DeliveryResult.UNKNOWN}


class NotificationDelivery:
    def __init__(self, *, discord, discord_id_for: Callable[[str], str | None], router=None, embed_for: Callable | None = None,
                 view_for: Callable | None = None, style_for: Callable | None = None, rich_for: Callable | None = None,
                 heading_for: Callable[[str], str | None] | None = None, typed=None, now: Callable | None = None, chaster_router=None,
                 picture_for: Callable[[dict], bytes | None] | None = None, chaster_fallback=None) -> None:
        self._discord = discord
        self._discord_id_for = discord_id_for
        self._router = router
        self._embed_for = embed_for
        self._view_for = view_for
        self._style_for = style_for
        self._rich_for = rich_for
        self._heading_for = heading_for
        # The Chaster channel in full (owner, 2026-11-28): messaging.typed_actions.TypedActions; a notice with buttons for a user who reads
        # them on Chaster goes there with numbered options instead of to Discord.
        self._typed = typed
        self._now = now
        self._chaster_router = chaster_router      # an additional wearer's own Chaster route (their routes table), when not the main router
        self._picture_for = picture_for
        self._chaster_fallback = chaster_fallback  # D275: the router to the Chaster chat of someone who moved to Discord, for when Discord refuses

    def _chaster_parts(self, notification: Notification) -> tuple[str, tuple[bytes, ...]]:
        """D117: the notice's text for Chaster chat (embed fields included) and its drawn card as a picture."""
        from messaging.chaster_reply import chaster_text, pictures_of
        spec = notification.embed
        if (spec is None or not spec.card) and self._style_for is not None:
            styled = self._style_for(notification.kind, notification.text, offer=bool(notification.actions))
            spec = spec if styled is None or not styled.card else styled
        return chaster_text(notification.text, notification.embed), pictures_of([spec], self._picture_for)

    def _on_discord(self, notification: Notification) -> bool:
        if notification.embed is not None or notification.actions or self._router is None:
            return True
        try:
            return self._router.channel_for(notification.user_id) is ChannelType.DISCORD
        except Exception:
            log_fallback(logger, "The wearer's channel could not be read; the notice keeps its usual path.")
            return False                         # unknown: the plain notice keeps its usual path

    def _on_chaster(self, notification: Notification) -> bool:
        router = self._chaster_router or self._router
        if router is None or self._typed is None or self._now is None:
            return False
        try:
            return router.channel_for(notification.user_id) is ChannelType.CHASTER
        except Exception:
            log_fallback(logger, "Whether the notice goes over Chaster could not be read; it goes by Discord.")
            return False

    async def __call__(self, notification: Notification) -> DeliveryResult:
        if self._on_chaster(notification):
            return await self._send_on_chaster(notification, self._chaster_router or self._router)
        result = await self._send_on_discord(notification)
        if result is DeliveryResult.UNDELIVERABLE and self._chaster_fallback is not None and self._typed is not None and self._now is not None:
            if await self._send_on_chaster(notification, self._chaster_fallback) is DeliveryResult.DELIVERED:
                logger.warning("Discord did not take a notice; it went to their Chaster chat.")
                return DeliveryResult.DELIVERED
        return result

    async def _send_on_chaster(self, notification: Notification, router) -> DeliveryResult:
        import asyncio
        body, pictures = await asyncio.to_thread(self._chaster_parts, notification)
        text = await asyncio.to_thread(self._typed.offer, notification.user_id, body, notification.actions, self._now())
        sent = await (router.send_to_user(notification.user_id, text, pictures=pictures) if pictures
                      else router.send_to_user(notification.user_id, text))
        return DeliveryResult.DELIVERED if sent else DeliveryResult.UNKNOWN

    async def _send_on_discord(self, notification: Notification) -> DeliveryResult:
        spec = notification.embed
        if spec is None and self._style_for is not None and self._on_discord(notification):
            spec = self._style_for(notification.kind, notification.text, offer=bool(notification.actions))
        if spec is None and not notification.actions and self._router is not None:
            sent = await self._router.send_to_user(notification.user_id, notification.text)
            return DeliveryResult.DELIVERED if sent else DeliveryResult.UNKNOWN
        target = self._discord_id_for(notification.user_id)
        if not target:
            return DeliveryResult.UNDELIVERABLE
        embed = None
        if spec is not None:
            heading = self._heading_for(notification.kind) if self._heading_for is not None else None
            if self._rich_for is not None:
                embed = self._rich_for(spec, heading)
            elif self._embed_for is not None:
                embed = self._embed_for(spec)
        view = self._view_for(notification.actions) if notification.actions and self._view_for is not None else None
        return _RESULT[await self._discord.send_outcome(target, notification.text, view=view, embed=embed)]
