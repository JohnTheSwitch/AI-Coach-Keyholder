"""
messaging/chaster_poller.py

ChasterConversationPoller (Phase C): Chaster has no webhooks, so inbound chat is polled. Only conversations of users who OPTED IN
(a stored `chaster` route, see messaging/routes.py) are polled, and only when the feature flag is on.

Rules (every one tested):
- The first poll of a conversation only ARMS it: existing messages are marked seen and never processed (no replay of history).
- Ordering of the provider's page is not assumed; messages are sorted by `createdAt` here.
- A message is handed on only if it is a plain `message` (not a `log` entry) sent BY THE OPTED-IN USER's own Chaster account and created
  after arming. Anything else in the conversation (the bot's own messages, other participants, system logs) is ignored: untrusted text from
  a third party never reaches the conversation. Of a message the owner wrote by hand from the keyholder account only the time is noted (D306).
- At most MAX_PER_POLL messages per conversation and poll are processed; the rest stay unseen and come with the next poll (D297: they were dropped).
- A message id is recorded as seen BEFORE it is handed on (at-most-once: a crash loses a message instead of answering it twice).
- A failure in one conversation never stops the others; nothing here raises into the caller.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path

from chaster.conversation_client import ChasterConversationClient
from chaster.repository import ChasterConnectionRepository
from chaster.token_manager import ChasterTokenManager
from infrastructure.clock import Clock
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import conversation_log
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from messaging.chaster_adapter import ChasterMessagingAdapter, picture_urls
from messaging.models import UnifiedMessage
from messaging.routes import MessageRouteRepository

logger = logging.getLogger("ai_coach_keyholder.messaging.chaster_poller")

__all__ = ["ChasterConversationPoller", "MAX_PER_POLL", "SEEN_RETENTION", "MAX_MESSAGE_AGE"]

MAX_PER_POLL = 100                       # D171: was 3, then 10. D297 (live, 2026-12-25): of 20 lines written one by one overnight, 11 were dropped. A whole page now
OLD_LIMIT, DROPPED_UNTIL = 10, "2026-12-25T10:40:00"        # D297: what the old limit had dropped until then is taken up once (it is a day old at most, then this finds nothing)
SEEN_RETENTION = timedelta(days=7)
MAX_MESSAGE_AGE = timedelta(days=1)      # older messages are never answered (the seen list is pruned after 7 days)


def _shape(message: dict) -> str:
    """The field names of a message, and of what is inside its attachments: never a value (D155; Chaster's attachment format is unknown here)."""
    def inner(value: object) -> str:
        item = value[0] if isinstance(value, list) and value else value
        return "(" + ", ".join(sorted(map(str, item))) + ")" if isinstance(item, dict) else f"({type(item).__name__})"
    return ", ".join(sorted(f"{k}{inner(v)}" if "attach" in str(k).lower() else str(k) for k, v in message.items()))


class ChasterConversationPoller:
    def __init__(
        self, db_path: str | Path, *, core: CoreDatabase | None = None, routes: MessageRouteRepository,
        connections: ChasterConnectionRepository, token_manager: ChasterTokenManager, client: ChasterConversationClient,
        adapter: ChasterMessagingAdapter, bot_user_id: str, clock: Clock, chaster_account_of=None,
    ) -> None:
        """`chaster_account_of(user_id)`: the Chaster account whose messages count as the user's own (default: the user's own connection in
        `connections`; a tenant passes its confirmed pairing, Phase E5)."""
        self.db_path = Path(db_path)
        self._core = core if core is not None else CoreDatabase(self.db_path)
        self._routes = routes
        self._connections = connections
        self._tokens = token_manager
        self._client = client
        self._adapter = adapter
        self._bot_user_id = bot_user_id
        self._clock = clock
        self._account_of = chaster_account_of or self._own_connection_account
        self.settles: str | None = None      # D306: the key of a notice to the owner that a message he writes himself settles
        self.read_ok = True                  # D171: whether the last round could read every conversation (deadlines wait for that at a start)

    def poll_once(self) -> list[UnifiedMessage]:
        """Blocking (HTTP + SQLite): call it from a worker thread. Returns the new messages to handle, oldest first."""
        out: list[UnifiedMessage] = []
        now, self.read_ok = self._clock.now(), True
        for user_id, conversation_id in self._routes.list_chaster_conversations():
            try:
                out.extend(self._poll_conversation(user_id, conversation_id, now))
            except Exception as exc:
                self.read_ok = False
                logger.warning("Polling a Chaster conversation failed (%s, status %s: %s).", type(exc).__name__,
                               getattr(exc, "status_code", None), str(exc)[:200])
        self._prune(now)
        return out

    # ------------------------------------------------------------------ internals

    def _poll_conversation(self, user_id: str, conversation_id: str, now: datetime) -> list[UnifiedMessage]:
        wearer_chaster_id = self._account_of(user_id)
        if not wearer_chaster_id:
            return []
        raw = self._tokens.call_with_token(
            self._bot_user_id, now=now,
            operation=lambda token: self._client.list_messages(access_token=token, conversation_id=conversation_id, limit=MAX_PER_POLL))
        armed_at = self._arm(user_id, conversation_id, now)
        seen = self._seen_ids(conversation_id)
        fresh = [m for m in raw if isinstance(m.get("_id"), str) and m["_id"] not in seen]
        fresh.sort(key=lambda m: str(m.get("createdAt", "")))
        if armed_at is None:                                     # first poll: remember what is there, process nothing
            logger.info("Started reading a Chaster conversation; %d earlier message(s) are left alone.", len(fresh))
            self._mark_seen(conversation_id, [m["_id"] for m in fresh], now)
            return []

        self._by_hand(conversation_id, fresh)
        eligible = []
        for m in fresh:
            why = self._refused(m, wearer_chaster_id, armed_at, now)
            if why is None:
                eligible.append(m)
            elif m.get("user") == wearer_chaster_id:             # D155: something of theirs was not handled, and they got no answer
                logger.warning("A Chaster message from the wearer was not handled: %s. Type %r, fields %s.", why, m.get("type"), _shape(m))
        eligible = self._dropped_before(conversation_id, raw, wearer_chaster_id, armed_at, now) + eligible
        accepted, later = eligible[:MAX_PER_POLL], {m["_id"] for m in eligible[MAX_PER_POLL:]}
        if later:
            logger.info("%d Chaster message(s) more than one poll takes; they come with the next one.", len(later))
            self.read_ok = False                                                   # deadlines at a start wait for them too
        self._mark_seen(conversation_id, [m["_id"] for m in fresh if m["_id"] not in later], now)           # BEFORE handing anything on
        return [self._adapter.unify(user_id=user_id, conversation_id=conversation_id, message=m) for m in accepted]

    def _by_hand(self, conversation_id: str, fresh: list[dict]) -> None:
        """D306: notes when the owner wrote here himself from the keyholder account (the time, never the text)."""
        ledger = getattr(self._client, "ledger", None)
        account = self._own_connection_account(self._bot_user_id) if ledger is not None and fresh else None
        at = ledger.look(conversation_id, fresh, account=account, answers=self.settles) if account else None
        if at is not None:
            conversation_log("The owner wrote here by hand (Chaster).", at=_iso(at))

    def _dropped_before(self, conversation_id: str, raw: list[dict], wearer_chaster_id: str, armed_at: datetime, now: datetime) -> list[dict]:
        """D297: messages an older version marked seen in one poll beyond its limit, and never handed on. Their mark is renewed first, so it happens once."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT message_id, seen_at FROM chaster_chat_seen WHERE conversation_id = ? AND seen_at < ?", (conversation_id, DROPPED_UNTIL))
        seen_at, batches = {r["message_id"]: r["seen_at"] for r in rows}, {}
        for m in sorted(raw, key=lambda m: str(m.get("createdAt", ""))):
            if m.get("_id") in seen_at and self._refused(m, wearer_chaster_id, armed_at, now) is None:
                batches.setdefault(seen_at[m["_id"]], []).append(m)
        lost = [m for batch in batches.values() for m in batch[OLD_LIMIT:]]
        if lost:
            logger.info("%d Chaster message(s) an older version had dropped are handled now.", len(lost))
            apply_transition(self._core, write=lambda tx, _s: [tx.execute(
                "UPDATE chaster_chat_seen SET seen_at = ? WHERE conversation_id = ? AND message_id = ?", (_iso(now), conversation_id, m["_id"])) for m in lost])
        return lost

    def _own_connection_account(self, user_id: str) -> str | None:
        connection = self._connections.get(user_id) if self._connections is not None else None
        return None if connection is None else connection.chaster_account_id

    @staticmethod
    def _refused(message: dict, wearer_chaster_id: str, armed_at: datetime, now: datetime) -> str | None:
        """Why this message is not processed, or None when it is."""
        text = message.get("message")
        if message.get("user") != wearer_chaster_id:
            return "not from the wearer"
        if message.get("type") != "message":
            return "not an ordinary message"
        if (not isinstance(text, str) or not text.strip()) and not picture_urls(message):
            return "no text and no picture"
        try:
            created = _parse_iso(str(message["createdAt"]))
        except (KeyError, ValueError, TypeError):
            return "no trustworthy time"
        if created < armed_at:
            return "sent before this conversation was read"
        return None if now - created <= MAX_MESSAGE_AGE else "too old"

    def _arm(self, user_id: str, conversation_id: str, now: datetime) -> datetime | None:
        """Returns the arming time, or None when this very call armed the conversation."""
        def write(tx: Transaction, _s: object) -> datetime | None:
            row = tx.fetch_one("SELECT armed_at FROM chaster_chat_state WHERE conversation_id = ?", (conversation_id,))
            if row is None:
                tx.execute("INSERT INTO chaster_chat_state (conversation_id, user_id, armed_at, last_polled_at) VALUES (?, ?, ?, ?)",
                           (conversation_id, user_id, _iso(now), _iso(now)))
                return None
            tx.execute("UPDATE chaster_chat_state SET last_polled_at = ? WHERE conversation_id = ?", (_iso(now), conversation_id))
            return _parse_iso(row["armed_at"])

        return apply_transition(self._core, write=write)

    def _seen_ids(self, conversation_id: str) -> set[str]:
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT message_id FROM chaster_chat_seen WHERE conversation_id = ?", (conversation_id,))
        return {r["message_id"] for r in rows}

    def _mark_seen(self, conversation_id: str, ids: list[str], now: datetime) -> None:
        if not ids:
            return

        def write(tx: Transaction, _s: object) -> None:
            for message_id in ids:
                tx.execute("INSERT OR IGNORE INTO chaster_chat_seen (conversation_id, message_id, seen_at) VALUES (?, ?, ?)",
                           (conversation_id, message_id, _iso(now)))

        apply_transition(self._core, write=write)

    def _prune(self, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> None:
            tx.execute("DELETE FROM chaster_chat_seen WHERE seen_at < ?", (_iso(now - SEEN_RETENTION),))

        try:
            apply_transition(self._core, write=write)
        except Exception:
            logger.exception("Pruning the Chaster chat state failed.")
