"""
messaging/join_requests.py

New wearers over Chaster (owner, 2026-11-28: "You approve first"). Someone unknown messages the keyholder account: the inbox watch records a
join request and forwards the message to the owner with Approve / Ignore. Before he approves they get at most his own saved message (D287,
messaging/applicants.py), never an invitation. Approve invites them
(`TenantRegistry.invite_chaster`) and sends the invitation into their Chaster conversation; they `accept` there, and from then on they are an
additional wearer whose channel is Chaster. Only the owner's own press decides (the facade resolves who pressed first).
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Callable

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.messaging.join_requests")

__all__ = ["JoinRequests"]


def _buttons(request_id: str) -> tuple[ActionSpec, ...]:
    return (ActionSpec(action_id=f"joinreq:approve:{request_id}", label="Approve: invite them", style="success"),
            ActionSpec(action_id=f"joinreq:ignore:{request_id}", label="Ignore"))


class JoinRequests:
    def __init__(self, core: CoreDatabase, *, owner_user_id: str | None, resolve_user: Callable[[str], str | None],
                 invite: Callable[[str, str, datetime], object], send: Callable[[str, str], bool], invitation: Callable[[str], str],
                 now: Callable[[], datetime]) -> None:
        """`invite(account, name, now)` registers the invited tenant (raises when refused); `send(conversation_id, text)` writes into the
        Chaster conversation; `invitation(name)` is the invitation text the wearer accepts."""
        self._core, self._owner, self._resolve = core, owner_user_id, resolve_user
        self._invite, self._send, self._invitation, self._now = invite, send, invitation, now

    def record(self, *, account: str, username: str, conversation_id: str, now: datetime) -> tuple[str, tuple] | None:
        """(request id, the owner's buttons) for a new request, or None while one is already open for that account."""
        request_id = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM chaster_join_requests WHERE chaster_account_id = ? AND status = 'open'", (account,)):
                return False
            tx.execute("INSERT INTO chaster_join_requests (id, chaster_account_id, username, conversation_id, status, created_at) "
                       "VALUES (?, ?, ?, ?, 'open', ?)", (request_id, account, username[:64], conversation_id, _iso(now)))
            write_event(tx, DomainEvent(event_type="messaging.join_requested", source_module="messaging", occurred_at=now,
                                        payload={"join_request_id": request_id}))
            return True

        if not apply_transition(self._core, write=write):
            return None
        return request_id, _buttons(request_id)

    def heard_before(self, account: str) -> tuple[bool, tuple]:
        """D287: (any earlier request of that account, the buttons of the one still open)."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT id, status FROM chaster_join_requests WHERE chaster_account_id = ? ORDER BY created_at DESC", (account,))
        still = next((r["id"] for r in rows if r["status"] == "open"), None)
        return bool(rows), _buttons(still) if still is not None else ()

    def press(self, *, discord_user_id: str, action: str, ident: str) -> OutgoingMessage:
        user = self._resolve(discord_user_id)
        if user is None or not self._owner or user != self._owner:
            return OutgoingMessage(text="Only the keyholder can decide this.")
        now = self._now()
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM chaster_join_requests WHERE id = ?", (ident,))
        if row is None or row["status"] != "open":
            return OutgoingMessage(text="This was already decided.")
        if action == "ignore":
            self._decide(ident, "ignored", now)
            return OutgoingMessage(text="Ignored. Nothing was sent to them.")
        if action != "approve":
            return OutgoingMessage(text="That isn't one of the options.")
        try:
            self._invite(row["chaster_account_id"], row["username"], now)
        except Exception as exc:
            logger.warning("Inviting %s over Chaster was refused (%s: %s).", row["username"], type(exc).__name__, exc)
            return OutgoingMessage(text=f"Not invited: {exc}")
        self._decide(ident, "approved", now)
        sent = self._send(row["conversation_id"], self._invitation(row["username"]))
        decision("join", "Approved: the invitation was sent over Chaster." if sent else "Approved, but the invitation could not be sent over Chaster; "
                 "it goes out when they write next.", name=row["username"], join_request_id=ident)
        return OutgoingMessage(text=f"Invited {row['username']}. The invitation is in their Chaster conversation; they must reply `accept` there."
                               if sent else f"Invited {row['username']}, but the invitation could not be sent on Chaster yet; it is sent again "
                               "when they write next.")

    def _decide(self, ident: str, status: str, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE chaster_join_requests SET status = ?, decided_at = ? WHERE id = ? AND status = 'open'",
                          (status, _iso(now), ident)).rowcount:
                write_event(tx, DomainEvent(event_type="messaging.join_request_decided", source_module="messaging", occurred_at=now,
                                            payload={"join_request_id": ident, "status": status}))

        apply_transition(self._core, write=write)
