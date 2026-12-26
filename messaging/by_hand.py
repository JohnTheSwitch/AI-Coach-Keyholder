"""
messaging/by_hand.py

D306 (owner, 2026-12-26): he had sent a new wearer the lock password himself, from the keyholder account, and was still told that they were
waiting. The bot writes from the same account, so a digest of everything it sends is kept (`note_sent`, BEFORE the message goes out); a
message of that account without one was written by him. Only its time is kept, never the text. One ledger over the owner's database serves
every wearer's chat. Best effort: nothing here raises.
"""

from __future__ import annotations

import hashlib
import html
import logging
from datetime import datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import apply_transition
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso

logger = logging.getLogger("ai_coach_keyholder.messaging.by_hand")

__all__ = ["HandWritten"]

KEPT = timedelta(days=7)


def _digest(text: str) -> str:
    """Letters and digits only: Chaster may trim or escape a text."""
    plain = html.unescape(text)
    return hashlib.sha256(("".join(c for c in plain if c.isalnum()).lower() or "".join(plain.split())).encode("utf-8")).hexdigest()


class HandWritten:
    def __init__(self, core: CoreDatabase) -> None:
        self._core = core

    def note_sent(self, conversation_id: str, text: str, now: datetime) -> None:
        def write(tx, _s: object) -> None:
            tx.execute("INSERT OR REPLACE INTO chaster_sent (conversation_id, digest, sent_at) VALUES (?, ?, ?)", (conversation_id, _digest(text), _iso(now)))
            tx.execute("DELETE FROM chaster_sent WHERE sent_at < ?", (_iso(now - KEPT),))

        try:
            apply_transition(self._core, write=write)
        except Exception:
            logger.exception("A sent Chaster message could not be noted.")

    def look(self, conversation_id: str, messages: list[dict], *, account: str, answers: str | None = None) -> datetime | None:
        """The time of the newest of `messages` that `account` wrote by hand, now noted; None without one. `answers`: how the key of a
        notice to him begins that such a message settles; it is taken back while it still waits."""
        try:
            with self._core.transaction() as tx:
                since = _parse_iso(tx.fetch_one("SELECT applied_at FROM schema_version WHERE version = 151")["applied_at"])
                sent = {r["digest"] for r in tx.fetch_all("SELECT digest FROM chaster_sent WHERE conversation_id = ?", (conversation_id,))}
            times = []
            for m in messages:
                text = m.get("message")
                if m.get("user") != account or m.get("type") != "message" or not isinstance(text, str) or not text.strip() or _digest(text) in sent:
                    continue
                try:
                    at = _parse_iso(str(m["createdAt"]))
                except (KeyError, ValueError, TypeError):
                    continue
                if at >= since:                                    # what the bot sent before this existed has no digest
                    times.append(at)
            if not times:
                return None
            newest = max(times)

            def write(tx, _s: object) -> None:
                tx.execute("INSERT INTO chaster_by_hand (conversation_id, written_at) VALUES (?, ?) ON CONFLICT (conversation_id) DO UPDATE "
                           "SET written_at = MAX(written_at, excluded.written_at)", (conversation_id, _iso(newest)))
                if answers:
                    tx.execute("DELETE FROM notifications WHERE substr(dedupe_key, 1, ?) = ? AND status = 'pending' AND attempts = 0", (len(answers), answers))

            apply_transition(self._core, write=write)
            return newest
        except Exception:
            logger.exception("Messages written by hand could not be noted.")
            return None

    def last(self, conversation_id: str | None) -> datetime | None:
        if not conversation_id:
            return None
        try:
            with self._core.transaction() as tx:
                row = tx.fetch_one("SELECT written_at FROM chaster_by_hand WHERE conversation_id = ?", (conversation_id,))
            return None if row is None else _parse_iso(row["written_at"])
        except Exception:
            logger.exception("When he last wrote by hand could not be read.")
            return None
