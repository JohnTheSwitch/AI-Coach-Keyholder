"""
chaster_execution/extension_journal.py

D123 (owner, 2026-12-05: "When it is a self lock, the system has to be able to change the extensions how it needs"; an extension change the
bot did not make: "Finding + put back"). Every extension edit the bot sends (`ChasterHttpTransport.set_extensions`, whichever path asks
for it: the extension guard, exemption openings and putting them back, the extension review, the tasks setup, the single-account check) is
written here BEFORE the call. In single-account mode the bot and the wearer edit through the same account, so the time is the only thing
that tells the self-edit watch (infractions/self_extension_edit.py) whose edit an `extension_updated` history entry was.

Fail closed: if the journal cannot be written, the transport sends nothing (NOT_SENT, tried again later). An unrecorded edit of the bot's
would read as his.

Read API: `get_bot_extension_writes(core, since)`: the times the bot sent an extension edit since `since`, oldest first.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso

__all__ = ["ExtensionJournal", "get_bot_extension_writes"]


class ExtensionJournal:
    """`journal(lock_id, at)`: records one extension edit the bot is about to send; raises if it could not (then nothing is sent)."""

    def __init__(self, core: CoreDatabase) -> None:
        self._core = core

    def __call__(self, lock_id: str, at: datetime) -> None:
        row_id = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO bot_extension_writes (id, lock_id, sent_at) VALUES (?, ?, ?)", (row_id, lock_id[:64], _iso(at)))

        def events(tx: Transaction, _s: object, _r: object) -> None:
            write_event(tx, DomainEvent(event_type="chaster_execution.extension_write_recorded", source_module="chaster_execution",
                                        payload={"write_id": row_id, "lock_id": lock_id[:64]}, occurred_at=at))

        apply_transition(self._core, write=write, events=events)


def get_bot_extension_writes(core: CoreDatabase, since: datetime) -> list[datetime]:
    with core.transaction() as tx:
        if tx.fetch_one("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bot_extension_writes'") is None:
            return []
        rows = tx.fetch_all("SELECT sent_at FROM bot_extension_writes WHERE sent_at >= ? ORDER BY sent_at", (_iso(since),))
    return [_parse_iso(r["sent_at"]) for r in rows]
