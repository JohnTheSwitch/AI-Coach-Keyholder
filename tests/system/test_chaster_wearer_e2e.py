"""Owner, 2026-12-05: "I want multi wearer to be completely functional." A wearer who joined over Chaster only, end to end through the real tenant
runtime: onboarding, commands, numbered answers, notices with their cards as pictures, and nothing reaching anyone else. No network, no Discord."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest

from application.models import ActionSpec, EmbedSpec
from messaging.models import ChannelType
from messaging.routes import MessageRouteRepository
from notifications.delivery import NotificationDelivery
from notifications.queue import NotificationQueue
from system.tenant_factory import TenantFactory
from tests.system.test_managed_locks_e4 import Chaster, Tokens, kh_connections
from tests.system.test_tenant_factory import NOW, World

ACCOUNT = "a1b2c3d4e5f6a7b8c9d0"
CONV = f"conv-{ACCOUNT}"


def run(coro):
    return asyncio.run(coro)


class Conversations:
    """Fake Chaster chat with picture uploads; every call is recorded."""

    def __init__(self) -> None:
        self.pages: dict[str, list[dict]] = {}
        self.sent: list[tuple[str, str, str | None]] = []
        self.uploads: list[tuple[bytes, ...]] = []

    def find_conversation_by_user(self, *, access_token, chaster_user_id):
        return {"_id": f"conv-{chaster_user_id}"}

    def list_messages(self, *, access_token, conversation_id, limit=50):
        return list(self.pages.get(conversation_id, []))

    def upload_pictures(self, *, access_token, pictures):
        self.uploads.append(tuple(pictures))
        return f"att-{len(self.uploads)}"

    def send_message(self, *, access_token, conversation_id, message, attachments=None):
        self.sent.append((conversation_id, message, attachments))
        return {"_id": "out"}


class NoDiscord:
    def __init__(self) -> None:
        self.sent = []

    async def send_outcome(self, target, text, *, view=None, embed=None):
        self.sent.append((target, text))
        raise AssertionError("a Chaster-only wearer never gets a Discord message")


class E2E:
    def __init__(self, tmp_path) -> None:
        from visuals.cards import render
        from visuals.style import heading_for, style_for
        self.w = World(tmp_path)
        self.conv = Conversations()
        self.discord = NoDiscord()
        config = replace(self.w.config, chaster_execution_keyholder_user_id="bot")

        def delivery(wearer_id, discord_id, **chaster):
            return NotificationDelivery(discord=self.discord, discord_id_for=lambda u: discord_id if u == wearer_id else None,
                                        style_for=style_for, heading_for=heading_for, picture_for=render, **chaster)

        shared = replace(self.w.shared, config=config, lock_client=Chaster(), keyholder_token_manager=Tokens(),
                         keyholder_connections=kh_connections(("locks", "keyholder", "messaging")), chat_enabled=True,
                         conversation_client=self.conv, notification_delivery_factory=delivery)
        self.reg = self.w.platform.registry
        tenant = self.reg.invite_chaster(display_name="Dash", chaster_account_id=ACCOUNT, invited_by="owner", now=NOW)
        self.reg.accept_chaster(chaster_account_id=ACCOUNT, now=NOW)
        self.tenant_id = tenant.id
        factory = TenantFactory(registry=self.reg, shared=shared, tenant_dir=self.w.platform.tenant_dir)
        # As in bot/discord_bot.py: the gateway's wearer commands (halt, resume, leave, timezone, ...) come first over Chaster too.
        from database.database import Database
        from system.tenant_gateway import TenantGateway
        from system.tenant_loops import TenantLoopSupervisor
        from tenancy.admin import TenantAdmin
        self.supervisor = TenantLoopSupervisor(registry=self.reg, factory=factory, interval_seconds=60)
        self.gateway = TenantGateway(
            registry=self.reg, supervisor=self.supervisor,
            admin=TenantAdmin(registry=self.reg, halt=self.w.platform.halt, owner_user_id="owner-1", clock=self.w.clock),
            owner_user_id="owner-1", tenant_zero_handler=lambda incoming: None, tenant_zero_db=Database(self.w.main_path, core=self.w.main),
            tenant_dir=self.w.platform.tenant_dir, clock=self.w.clock)
        shared.chaster_pre["fn"] = lambda tenant_id, text: asyncio.run(self.gateway.chaster_command(tenant_id, text))
        self.runtime = factory.build(tenant.id)
        self.n = 0
        self.runtime.chat_poller.poll_once()                    # arms the conversation (older messages are never answered)

    def say(self, text: str) -> str:
        """The wearer writes in their Chaster conversation; returns the bot's answer there."""
        self.n += 1
        before = len(self.conv.sent)
        self.conv.pages[CONV] = [{"_id": f"m{self.n}", "user": ACCOUNT, "message": text, "type": "message",
                                  "createdAt": (NOW + timedelta(minutes=self.n)).isoformat().replace("+00:00", "Z")}]
        for m in self.runtime.chat_poller.poll_once():
            run(self.runtime.chat_adapter.handle_incoming_message(m))
        return "\n---\n".join(s[1] for s in self.conv.sent[before:])


@pytest.fixture
def e(tmp_path):
    return E2E(tmp_path)


def test_their_route_is_chaster_from_the_start(e) -> None:
    route = MessageRouteRepository(e.runtime.db_path, core=e.runtime.core).get_route(e.runtime.wearer_user_id)
    assert route.channel is ChannelType.CHASTER and route.chaster_conversation_id == CONV


def test_onboarding_commands_and_conversation_all_work_over_chaster(e) -> None:
    first = e.say("hi")
    assert first and "language" in first.lower()
    for answer in ("english", "neutral", "alex"):
        assert e.say(answer)
    assert e.say("hello") == "a reply"                                               # the model, as on Discord
    assert "timezone" in e.say("timezone").lower()                                    # a gateway command
    assert "Europe/Berlin" in e.say("timezone Europe/Berlin")
    assert e.say("milestones off") and e.say("features") and "week" in e.say("weekly review").lower()
    assert "halt" in e.say("halt").lower() and e.reg.get(e.tenant_id).status.value == "active"
    assert e.discord.sent == [] and all(s[0] == CONV for s in e.conv.sent)


def test_a_notice_with_buttons_and_a_card_arrives_as_a_picture_and_a_number_presses_it(e) -> None:
    for text in ("hi", "english", "neutral", "alex"):
        e.say(text)
    pressed = []

    class Facade:
        def press(self, *, discord_user_id, action, ident):
            pressed.append((discord_user_id, action, ident))
            return "Marked as done."

    e.runtime.dm_actions["board"] = Facade()
    ident = "1" * 36
    NotificationQueue(e.runtime.db_path, core=e.runtime.core).enqueue(
        user_id=e.runtime.wearer_user_id, kind="task_board", dedupe_key="t1", now=NOW, immediate=True,
        text="Your task: kneel for five minutes.", embed=EmbedSpec(title="Task", description="x", card={"type": "task", "title": "Task",
                                                                                                     "body": "Kneel for five minutes."}),
        actions=(ActionSpec(action_id=f"board:done:{ident}", label="Done"),))
    before = len(e.conv.sent)
    assert run(e.runtime.notifications.run_once(NOW + timedelta(minutes=30))) == 1
    conv, text, attachment = e.conv.sent[before]
    assert conv == CONV and "1 = Done" in text and attachment == "att-1" and e.conv.uploads[0][0][:4] == b"\x89PNG"
    assert e.say("1") == "Marked as done."
    assert pressed == [(f"internal:{e.runtime.wearer_user_id}", "done", ident)]
