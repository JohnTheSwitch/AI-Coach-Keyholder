"""New wearers over Chaster (owner, 2026-11-28): a stranger's message becomes a join request the owner approves; the invitation and
`accept` go over Chaster; a wearer's own chat is never forwarded to the owner. No network."""

from __future__ import annotations

from datetime import datetime, timezone

from application.models import OutgoingMessage
from messaging.join_requests import JoinRequests
from messaging.keyholder_inbox import KeyholderInboxWatch
from tests.lines.test_lines import core

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
STRANGER = "a1b2c3d4e5f6a7b8c9d0e1f2"


class Tokens:
    def call_with_token(self, user, *, now, operation):
        return operation("t")


class Client:
    def __init__(self):
        self.conversations = []

    def list_conversations(self, *, access_token, status):
        return [c for c in self.conversations if c["status"] == status]

    def list_messages(self, *, access_token, conversation_id, limit=50):
        return [c["lastMessage"] for c in self.conversations if c["_id"] == conversation_id]


def conversation(cid, sender, text, mid):
    return {"_id": cid, "status": "pending", "users": [{"_id": sender, "username": "HyperDash"}],
            "lastMessage": {"_id": mid, "user": sender, "message": text}}


def watch(db, client, told):
    return KeyholderInboxWatch(db, tokens=Tokens(), client=client, keyholder_user_id="kh", own_account_id=lambda: "botaccount1",
                               owner_account_id="owneraccount1", notify=lambda key, text, *actions: told.append((text, actions)))


def test_a_stranger_becomes_a_request_and_only_the_owner_approves(tmp_path) -> None:
    db = core(tmp_path)
    client, told, invited, sent = Client(), [], [], []
    w = watch(db, client, told)
    w.run(NOW)                                                                   # the baseline
    w.join = JoinRequests(db, owner_user_id="owner", resolve_user=lambda d: d.removeprefix("internal:"),
                          invite=lambda account, name, now: invited.append((account, name)),
                          send=lambda cid, text: sent.append((cid, text)) or True, invitation=lambda name: f"Hello {name}.", now=lambda: NOW)
    w.tenant_status = lambda account: None
    client.conversations = [conversation("c1", STRANGER, "Can I join?", "m1")]
    assert w.run(NOW) == 1
    text, actions = told[-1]
    assert "Should they join" in text and actions and sent == []                # nothing sent to them before he approves
    approve = actions[0][0].action_id
    scope, action, ident = approve.split(":")
    assert "Only the keyholder" in w.join.press(discord_user_id="internal:someone", action=action, ident=ident).text
    reply = w.join.press(discord_user_id="internal:owner", action=action, ident=ident)
    assert isinstance(reply, OutgoingMessage) and invited == [(STRANGER, "HyperDash")] and sent == [("c1", "Hello HyperDash.")]
    assert w.join.press(discord_user_id="internal:owner", action=action, ident=ident).text == "This was already decided."


def test_a_wearers_chat_is_never_forwarded_and_an_invited_one_is_answered(tmp_path) -> None:
    db = core(tmp_path)
    client, told, answered = Client(), [], []
    w = watch(db, client, told)
    w.run(NOW)
    status = {"wearer000001": "active", "invited00001": "invited"}
    w.tenant_status = status.get
    w.on_invited = lambda account, cid, text: answered.append((account, cid, text))
    client.conversations = [conversation("c2", "wearer000001", "private things", "m2"), conversation("c3", "invited00001", "accept", "m3")]
    assert w.run(NOW) == 0 and told == []
    assert answered == [("invited00001", "c3", "accept")]


def test_chaster_invite_and_accept_in_the_registry(tmp_path) -> None:
    from tenancy.registry import TenantRegistry
    from tenancy.platform_db import open_platform_db
    reg = TenantRegistry(open_platform_db(tmp_path / "platform.sqlite"))
    tenant = reg.invite_chaster(display_name="HyperDash", chaster_account_id=STRANGER, invited_by="owner:o", now=NOW)
    assert tenant.status.value == "invited" and tenant.discord_id is None and reg.find_by_chaster_account(STRANGER).id == tenant.id
    assert reg.accept_chaster(chaster_account_id=STRANGER, now=NOW).status.value == "active"
    assert reg.leave_chaster(chaster_account_id=STRANGER, now=NOW).status.value == "removed"
