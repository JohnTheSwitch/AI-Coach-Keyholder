"""
release_engine/partner.py

Owner, 2026-11-29: a release with a partner costs 1 token, or 2 during a Penalty Window, and may be borrowed: the balance may go down to minus
the cost, so it is possible whenever there is no debt yet. The next tokens earned pay the debt back by themselves (the balance is SUM(delta)).
Called by the exemptions module inside its own transaction (the opening and the spend are one write, or neither happens).
"""

from __future__ import annotations

from datetime import datetime

from infrastructure.database import Transaction
from release_engine.ledger import LedgerEntryType, balance, insert_entry

__all__ = ["PARTNER_REASON", "partner_cost", "spend_in_transaction"]

PARTNER_REASON = "partner_release"


def partner_cost(in_penalty_window: bool) -> int:
    return 2 if in_penalty_window else 1


def spend_in_transaction(tx: Transaction, *, user_id: str, cost: int, exemption_id: str, now: datetime) -> str | None:
    """The SPEND row's id, or None when it would borrow more than `cost` (there is already a debt)."""
    if balance(tx, user_id) - cost < -cost:
        return None
    return insert_entry(tx, user_id=user_id, delta=-cost, entry_type=LedgerEntryType.SPEND, reason_code=PARTNER_REASON, now=now,
                        source_event_id=f"partner:{exemption_id}")
