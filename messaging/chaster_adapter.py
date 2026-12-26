"""
messaging/chaster_adapter.py

ChasterMessagingAdapter (v0.39 dual-role, Phase C): the Chaster chat channel behind the channel-neutral interface.

OUTBOUND  `send_message(conversation_id, text)` -> `POST /conversations/{id}` with the bot (keyholder) account's token, scope
          `messaging`. Long text is split into conservative chunks (Chaster documents no length limit). Best effort: returns False,
          never raises. Runs the blocking HTTP call on a worker thread.
          D117 (owner, 2026-12-05): `pictures` (drawn cards and charts, PNG) are uploaded first (`POST /files/upload`) and attached to
          the first chunk; a failed upload sends the text alone, so a picture never costs the message.
INBOUND   `handle_incoming_message(unified)` passes a normalised message to the injected handler and replies on the same
          conversation; the handler may return text or a `ChasterReply` (text plus pictures, messaging/chaster_reply.py). The handler is the application's CONVERSATION-ONLY entry: a Chaster message is untrusted text and is never
          matched against commands, onboarding or approvals (see ApplicationService.handle_conversation_only).

Secrecy: this module imports nothing from the release engine, the rules engine or the Trust Manager (AST-guarded in tests), so no
release timing or plan data can reach a Chaster message through it; whatever the conversation engine says has already passed the
same guardrails and coarse context as on Discord.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Awaitable, Callable
from urllib.parse import urlsplit

from chaster.conversation_client import MESSAGING_SCOPE, ChasterConversationClient
from chaster.repository import ChasterConnectionRepository
from chaster.token_manager import ChasterTokenManager
from infrastructure.clock import Clock
from infrastructure.time_format import parse_iso
from messaging.adapter import BaseMessagingAdapter
from messaging.chaster_reply import ChasterReply
from messaging.discord_adapter import split_message
from messaging.models import ChannelType, UnifiedMessage
from messaging.no_faults import ONCE_MORE

logger = logging.getLogger("ai_coach_keyholder.messaging.chaster")
UPLOAD_RETRY_SECONDS = 5.0

__all__ = ["ChasterMessagingAdapter", "in_parts", "CHASTER_CHUNK_CHARS", "MAX_PICTURES", "picture_urls"]

CHASTER_CHUNK_CHARS = 1500           # conservative: the OpenAPI document gives no maximum
CHUNK_PAUSE_SECONDS = 1.5
MAX_PICTURES = 2                     # read per message, as on Discord


def in_parts(text: str) -> list[str]:
    """D176 (live, 2026-12-10): a long training plan was sent as two messages in one second, and Chaster showed the end of the first as the last thing in the chat. So each part
    says which one it is, and a part ends before a heading or an empty line where that leaves it at least half full."""
    limit = CHASTER_CHUNK_CHARS - len("(99/99)\n")
    if len(text) <= CHASTER_CHUNK_CHARS:
        return split_message(text, CHASTER_CHUNK_CHARS)
    parts, rest = [], text
    while len(rest) > limit:
        cut = max(rest.rfind("\n\n", 0, limit), rest.rfind("\n**", 0, limit))
        if cut < limit // 2:
            cut = rest.rfind("\n", 0, limit)
        cut = limit if cut <= 0 else cut
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip("\n") if cut != limit else rest[cut:]
    parts = [p for p in (*parts, rest) if p.strip()]
    return [f"({n}/{len(parts)})\n{part}" for n, part in enumerate(parts, start=1)] if len(parts) > 1 else parts


def _sent_at(message: dict) -> datetime | None:
    try:
        return parse_iso(str(message["createdAt"]))
    except (KeyError, TypeError, ValueError):
        return None


def picture_urls(message: dict) -> tuple[str, ...]:
    """D168: the files attached to a chat message (MessageForPublic.attachments: AppFileForPublic {url, width?, height?})."""
    files = message.get("attachments")
    return tuple(f["url"] for f in files if isinstance(f, dict) and isinstance(f.get("url"), str) and f["url"].strip())[:MAX_PICTURES] if isinstance(files, list) else ()


class ChasterMessagingAdapter(BaseMessagingAdapter):
    channel_type = ChannelType.CHASTER

    def __init__(
        self, *, token_manager: ChasterTokenManager, client: ChasterConversationClient,
        connections: ChasterConnectionRepository, bot_user_id: str, clock: Clock,
        handler: Callable[[UnifiedMessage], Awaitable[str | ChasterReply | None]] | None = None,
    ) -> None:
        if not bot_user_id or not bot_user_id.strip():
            raise ValueError("bot_user_id must be a non-empty string.")
        self._tokens = token_manager
        self._client = client
        self._connections = connections
        self._bot_user_id = bot_user_id
        self._clock = clock
        self._handler = handler
        self._pause: Callable[[float], None] = time.sleep

    async def send_message(self, target_id: str, content: str, *, pictures: tuple[bytes, ...] = ()) -> bool:
        if not isinstance(target_id, str) or not target_id.strip() or not isinstance(content, str) or not content.strip():
            return False
        return await asyncio.to_thread(self._send_sync, target_id, content, tuple(pictures or ()))

    def unify(self, *, user_id: str, conversation_id: str, message: dict) -> UnifiedMessage:
        async def respond(text: str) -> bool:
            return await self.send_message(conversation_id, text)

        text = message.get("message")
        return UnifiedMessage(
            user_id=user_id, channel_type=ChannelType.CHASTER, content=text if isinstance(text, str) else "",
            raw_payload={"chaster_conversation_id": conversation_id, "chaster_message_id": str(message.get("_id", ""))},
            _responder=respond, pictures=picture_urls(message), sent_at=_sent_at(message),
        )

    def fetch_pictures(self, unified: UnifiedMessage) -> tuple[bytes, ...]:
        """Blocking (D168): the attached pictures that could be opened. Never raises; the log names the host only, never the address."""
        out = []
        for url in unified.pictures:
            try:
                out.append(self._tokens.call_with_token(self._bot_user_id, now=self._clock.now(),
                                                        operation=lambda token, u=url: self._client.download_picture(access_token=token, url=u)))
            except Exception as exc:
                logger.warning("A picture from Chaster chat could not be opened (host %s, %s, status %s: %s).", urlsplit(url).hostname, type(exc).__name__,
                               getattr(exc, "status_code", None), str(exc)[:200])
        return tuple(out)

    async def handle_incoming_message(self, payload: UnifiedMessage) -> None:
        if self._handler is None:
            return
        try:
            text = await self._handler(payload)
        except Exception:
            logger.exception("The message handler failed for a Chaster message.")
            text = ONCE_MORE
        if isinstance(text, ChasterReply):
            conversation_id = (payload.raw_payload or {}).get("chaster_conversation_id")
            if text.pictures and conversation_id:
                await self.send_message(conversation_id, text.text, pictures=text.pictures)
                return
            text = text.text
        if text:
            await payload.reply(text)

    def send_now(self, conversation_id: str, content: str, *, pictures: tuple[bytes, ...] = ()) -> bool:
        """Blocking send for worker threads (check-in prompts of additional wearers, owner 2026-11-28)."""
        if not isinstance(conversation_id, str) or not conversation_id.strip() or not isinstance(content, str) or not content.strip():
            return False
        return self._send_sync(conversation_id, content, tuple(pictures or ()))

    def send_whole(self, conversation_id: str, content: str) -> bool:
        """D287: the owner's own message in one piece, without "(1/2)" (1,700 characters went through on 2026-12-23)."""
        try:
            self._note(conversation_id, content)
            self._tokens.call_with_token(self._bot_user_id, now=self._clock.now(), operation=lambda token: self._client.send_message(
                access_token=token, conversation_id=conversation_id, message=content))
            return True
        except Exception as exc:
            logger.warning("Chaster delivery failed (%s, status %s: %s).", type(exc).__name__, getattr(exc, "status_code", None), str(exc)[:200])
            return False

    # ------------------------------------------------------------------ internals

    def _note(self, conversation_id: str, text: str) -> None:
        """D306: before it is sent, so a poll in between never takes it for one he wrote by hand."""
        ledger = getattr(self._client, "ledger", None)
        if ledger is not None:
            ledger.note_sent(conversation_id, text, self._clock.now())

    def _upload(self, pictures: tuple[bytes, ...]) -> str | None:
        """D117: the attachment token for these pictures, or None (no pictures, a client without uploads, or a failed upload)."""
        upload = getattr(self._client, "upload_pictures", None)
        if not pictures or upload is None:
            return None
        for attempt in (1, 2):                    # live, 2026-12-21: a weekly chart was lost to one HTTP 500; Chaster's errors pass in seconds
            try:
                return self._tokens.call_with_token(self._bot_user_id, now=self._clock.now(),
                                                    operation=lambda token: upload(access_token=token, pictures=pictures))
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                if attempt == 1 and (status is None or status >= 500):
                    time.sleep(UPLOAD_RETRY_SECONDS)
                    continue
                logger.warning("A picture for Chaster chat could not be uploaded (%s, status %s: %s); the text goes alone.", type(exc).__name__,
                               status, str(exc)[:200])
                return None
        return None

    def _send_sync(self, conversation_id: str, content: str, pictures: tuple[bytes, ...] = ()) -> bool:
        try:
            connection = self._connections.get(self._bot_user_id)
            if connection is None or MESSAGING_SCOPE not in connection.granted_scopes:
                logger.warning("Chaster messaging is unavailable: the bot account has no connection with the messaging scope.")
                return False
            attachment = self._upload(pictures)
            for n, chunk in enumerate(in_parts(content)):
                if n:
                    self._pause(CHUNK_PAUSE_SECONDS)                  # never two messages in the same second: their order in the chat is not certain then
                extra = {"attachments": attachment} if attachment else {}
                attachment = None                                     # the pictures go with the first chunk only
                self._note(conversation_id, chunk)
                self._tokens.call_with_token(
                    self._bot_user_id, now=self._clock.now(),
                    operation=lambda token, c=chunk, x=extra: self._client.send_message(
                        access_token=token, conversation_id=conversation_id, message=c, **x))
            return True
        except Exception as exc:
            logger.warning("Chaster delivery failed (%s, status %s: %s).", type(exc).__name__, getattr(exc, "status_code", None), str(exc)[:200])
            return False
