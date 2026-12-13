"""
release_engine/caged.py

Owner, 2026-11-29 ("Token and incident"): coming while locked costs 1 token. Charged when the incident (rule group CAGED_ORGASM) is confirmed,
in that event's transaction, whatever the balance: it is a consequence, so it may go negative (the next tokens pay it back). Given back as a
REVERSAL if the incident is withdrawn. Once per incident.

Owner, 2026-12-01 ("it should take two tokens when it is in penalty window, same as partner release taking two in pw"): 2 tokens when a
Penalty Window was already running when he owned up (`caged_cost`); a window his own incident opens does not count.

D197 (owner, 2026-12-13, yes): a slip during a Penalty Window feeds a spiral (each one pushes
the release further away, which makes the next one likelier). The second token comes back after EARN_BACK_DAYS clean days that earned
(paused days neither count nor break it) with no other slip charged in between (`earn_back_in_transaction`, asked by every daily evaluation,
so an older slip that already qualifies comes back at the next one). Once per slip; a withdrawal takes it back with the rest.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Callable

from infrastructure.database import Transaction
from infrastructure.time_format import iso, parse_iso
from release_engine.ledger import LedgerEntryType, insert_entry, reverse_entry

__all__ = ["RULE_GROUP", "REASON", "EARN_BACK_DAYS", "EARN_BACK_REASON", "caged_cost", "charge_in_transaction", "earn_back_in_transaction",
           "refund_in_transaction"]

RULE_GROUP = "CAGED_ORGASM"
REASON = "caged_orgasm"
EARN_BACK_DAYS = 7
EARN_BACK_REASON = "caged_orgasm_earned_back"


def _source(incident_id: str) -> str:
    return f"caged:{incident_id}"


def _back_source(incident_id: str) -> str:
    return f"caged_back:{incident_id}"


def _reversed(tx: Transaction, entry_id: str) -> bool:
    return tx.fetch_one("SELECT 1 FROM token_ledger WHERE reverses_entry_id = ?", (entry_id,)) is not None


def earn_back_in_transaction(tx: Transaction, *, user_id: str, now: datetime, local_day: Callable[[datetime], date],
                             day_end: Callable[[date], datetime]) -> list[date]:
    """D197: gives back one token of every two-token slip that is followed by EARN_BACK_DAYS clean, earning days with no other slip charged
    before the last of them ended. Returns the local day of each slip whose token came back now."""
    back = []
    for spend in tx.fetch_all("SELECT id, source_event_id, created_at FROM token_ledger WHERE user_id = ? AND entry_type = 'spend' AND reason_code = ? "
                              "AND delta <= -2 ORDER BY created_at", (user_id, REASON)):
        incident_id = str(spend["source_event_id"] or "")[len("caged:"):]
        if not incident_id or _reversed(tx, spend["id"]) or tx.fetch_one("SELECT 1 FROM token_ledger WHERE source_event_id = ?", (_back_source(incident_id),)):
            continue
        charged = parse_iso(spend["created_at"])
        days = tx.fetch_all("SELECT local_date FROM daily_evaluations WHERE user_id = ? AND local_date > ? AND clean = 1 AND COALESCE(paused, 0) = 0 "
                            "AND CAST(progress AS REAL) > 0 ORDER BY local_date LIMIT ?", (user_id, local_day(charged).isoformat(), EARN_BACK_DAYS))
        if len(days) < EARN_BACK_DAYS:
            continue
        until = day_end(date.fromisoformat(days[-1]["local_date"]))
        others = tx.fetch_all("SELECT id FROM token_ledger WHERE user_id = ? AND entry_type = 'spend' AND reason_code = ? AND id != ? AND created_at > ? "
                              "AND created_at < ?", (user_id, REASON, spend["id"], spend["created_at"], iso(until)))
        if any(not _reversed(tx, o["id"]) for o in others):
            continue                                            # another slip came first: this one stays at two tokens
        insert_entry(tx, user_id=user_id, delta=1, entry_type=LedgerEntryType.EARN, reason_code=EARN_BACK_REASON, now=now,
                     source_event_id=_back_source(incident_id))
        back.append(local_day(charged))
    return back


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
    earned_back = tx.fetch_one("SELECT id FROM token_ledger WHERE source_event_id = ? AND entry_type = 'earn'", (_back_source(incident_id),))
    if earned_back is not None:                                 # D197: the whole charge goes back, so the token it gave back goes too
        reverse_entry(tx, original_entry_id=earned_back["id"], reason_code="caged_orgasm_earned_back_withdrawn", now=now)
    return reverse_entry(tx, original_entry_id=row["id"], reason_code="caged_orgasm_withdrawn", now=now)
