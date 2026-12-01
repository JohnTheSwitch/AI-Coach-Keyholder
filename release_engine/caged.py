"""
release_engine/caged.py

Owner, 2026-11-29 ("Token and incident"): coming while locked costs 1 token. Charged when the incident (rule group CAGED_ORGASM) is confirmed,
in that event's transaction, whatever the balance: it is a consequence, so it may go negative (the next tokens pay it back). Given back as a
REVERSAL if the incident is withdrawn. Once per incident.

Owner, 2026-12-01 ("it should take two tokens when it is in penalty window, same as partner release taking two in pw"): 2 tokens when a
Penalty Window was already running when he owned up (`caged_cost`); a window his own incident opens does not count.
"""

from __future__ import annotations

from datetime import datetime

from infrastructure.database import Transaction
from release_engine.ledger import LedgerEntryType, insert_entry, reverse_entry

__all__ = ["RULE_GROUP", "REASON", "caged_cost", "charge_in_transaction", "refund_in_transaction"]

RULE_GROUP = "CAGED_ORGASM"
REASON = "caged_orgasm"


def _source(incident_id: str) -> str:
    return f"caged:{incident_id}"


def caged_cost(window_started_at: datetime | None, reported_at: datetime | None) -> int:
    """2 when a Penalty Window was already running when he owned up, else 1 (the same as a partner release)."""
    return 2 if window_started_at is not None and reported_at is not None and window_started_at < reported_at else 1


def charge_in_transaction(tx: Transaction, *, user_id: str, incident_id: str, now: datetime, cost: int = 1) -> str | None:
    if tx.fetch_one("SELECT 1 FROM token_ledger WHERE source_event_id = ? AND entry_type = 'spend'", (_source(incident_id),)):
        return None
    return insert_entry(tx, user_id=user_id, delta=-cost, entry_type=LedgerEntryType.SPEND, reason_code=REASON, now=now,
                        source_event_id=_source(incident_id))


def refund_in_transaction(tx: Transaction, *, incident_id: str, now: datetime) -> str | None:
    row = tx.fetch_one("SELECT id FROM token_ledger WHERE source_event_id = ? AND entry_type = 'spend'", (_source(incident_id),))
    if row is None:
        return None
    return reverse_entry(tx, original_entry_id=row["id"], reason_code="caged_orgasm_withdrawn", now=now)
