"""D275 (owner, 2026-12-23): a wearer who joined over Chaster continues the same lock on Discord."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from application.models import IncomingMessage
from messaging.models import ChannelType
from messaging.routes import MessageRouteRepository
from system.discord_move import OFFER, OFFER_ACTIONS, TEXTS, asks_for_discord, code_in
from system.tenant_gateway import TEXTS as GATEWAY
from tests.system.test_chaster_wearer_e2e import ACCOUNT, CONV, E2E, run
from tests.system.test_tenant_factory import NOW

DISCORD = "7000007"
APP = "123456789012345678"


class Discord:
    """Records what is sent; `refuse` answers like a person who blocked the bot."""

    def __init__(self) -> None:
        self.sent, self.refuse = [], False

    async def send_outcome(self, target, text, *, view=None, embed=None):
        from messaging.discord_adapter import DmOutcome
        if self.refuse:
            return DmOutcome.UNDELIVERABLE
        self.sent.append((target, text))
        return DmOutcome.DELIVERED


@pytest.fixture
def e(tmp_path):
    e = E2E(tmp_path)
    e.discord = Discord()
    e.gateway.discord_app_id = lambda: APP
    e.supervisor.runtimes[e.tenant_id] = e.runtime
    return e


def dm(e, text, who=DISCORD):
    return run(e.gateway.handle(IncomingMessage(channel="discord", external_user_id=who, text=text, received_at=NOW, external_message_id="d1")))


def code_from(text):
    return re.search(r"\b[A-Z0-9]{5}-[A-Z0-9]{5}\b", text)[0]


def move(e):
    answer = e.say("can we continue on Discord?")
    assert APP in answer and "integration_type=1" in answer
    return dm(e, code_from(answer))


def user_of(e):
    with e.supervisor.runtimes[e.tenant_id].core.transaction() as tx:
        return [(r["channel"], r["external_id"], r["user_account_id"]) for r in tx.fetch_all("SELECT * FROM user_channel_identities ORDER BY channel")]


def test_the_same_person_and_the_same_lock_continue_on_discord(e) -> None:
    before = e.runtime.wearer_user_id
    assert move(e).text == TEXTS["moved"]
    tenant = e.reg.get(e.tenant_id)
    assert tenant.discord_id == DISCORD and tenant.chaster_account_id == ACCOUNT and tenant.joined_over_chaster
    runtime = e.supervisor.runtimes[e.tenant_id]
    assert runtime is not e.runtime and runtime.wearer_user_id == before
    assert user_of(e) == [("chaster", ACCOUNT, before), ("discord", DISCORD, before)]
    routes = MessageRouteRepository(runtime.db_path, core=runtime.core)
    assert routes.get_route(before).channel is ChannelType.DISCORD and routes.list_chaster_conversations() == [(before, CONV)]
    reply = dm(e, "hello again")
    assert reply.text != GATEWAY["stranger"] and reply.log_db.db_path == runtime.db_path


def test_chaster_still_reaches_her_after_the_move(e) -> None:
    move(e)
    e.runtime = e.supervisor.runtimes[e.tenant_id]
    assert e.say("halt") == GATEWAY["halted"]


def test_notices_go_to_discord_and_back_to_chaster_when_discord_refuses(e) -> None:
    move(e)
    runtime = e.supervisor.runtimes[e.tenant_id]
    queue = runtime.notifications._queue
    queue.enqueue(user_id=runtime.wearer_user_id, kind="effects", dedupe_key="a", text="First notice", now=NOW, immediate=True)
    run(runtime.notifications.run_once(NOW + timedelta(minutes=5)))
    assert [t for t, _ in e.discord.sent] == [DISCORD]
    e.discord.refuse, before = True, len(e.conv.sent)
    queue.enqueue(user_id=runtime.wearer_user_id, kind="effects", dedupe_key="b", text="Second notice", now=NOW, immediate=True)
    run(runtime.notifications.run_once(NOW + timedelta(minutes=10)))
    assert any("Second notice" in s[1] for s in e.conv.sent[before:])


def test_going_back_survives_a_restart(e) -> None:
    move(e)
    runtime = e.supervisor.runtimes[e.tenant_id]
    routes = MessageRouteRepository(runtime.db_path, core=runtime.core)
    routes.set_route(user_id=runtime.wearer_user_id, channel=ChannelType.CHASTER, chaster_conversation_id=CONV, now=NOW)   # `channel chaster`
    run(e.supervisor.stop_tenant(e.tenant_id))
    run(e.supervisor.get_or_build(e.tenant_id))
    assert routes.get_route(runtime.wearer_user_id).channel is ChannelType.CHASTER


def test_a_code_works_once_for_a_day_and_not_for_somebody_already_here(e) -> None:
    code = code_from(e.say("discord"))
    newer = code_from(e.say("discord"))
    assert dm(e, code).text == TEXTS["wrong"]                                            # a newer code replaced it
    assert e.reg.move_to_discord(code=newer, discord_id=DISCORD, now=NOW + timedelta(hours=25)) is None
    e.reg.invite(display_name="Kai", discord_id="8000008", invited_by="owner", now=NOW)
    assert e.reg.move_to_discord(code=newer, discord_id="8000008", now=NOW) is None
    assert dm(e, newer.lower()).text == TEXTS["moved"]
    assert dm(e, newer, who="9000009").text == TEXTS["wrong"]


def test_guessing_is_stopped_and_a_stranger_stays_a_stranger(e) -> None:
    assert dm(e, "hello").text == GATEWAY["stranger"]
    assert [dm(e, "ABCDE-FGHJK").text for _ in range(6)][-2:] == [TEXTS["wrong"], GATEWAY["stranger"]]


def test_leaving_from_discord_ends_the_same_membership(e) -> None:
    move(e)
    dm(e, "leave confirm")
    assert e.reg.get(e.tenant_id).status.value == "removed"


def test_unpairing_keeps_who_they_are(e) -> None:
    move(e)
    e.reg.pair_lock(e.tenant_id, lock_id="lock12345", chaster_account_id=ACCOUNT, actor="system", now=NOW)
    e.reg.unpair(e.tenant_id, actor="wearer", now=NOW)
    assert e.reg.get(e.tenant_id).chaster_account_id == ACCOUNT


def test_yes_to_the_offer_gives_the_directions_and_no_stays(e) -> None:
    from messaging.typed_actions import TypedActions
    facade = e.runtime.dm_actions["discord"]
    facade._app_id = lambda: APP
    for answer, expected in (("no thanks", None), ("no", TEXTS["stay"]), ("yes", "3. Send me this code there")):
        TypedActions(e.runtime.core).offer(e.runtime.wearer_user_id, OFFER, OFFER_ACTIONS, NOW)
        if expected is not None:
            assert expected in e.say(answer)
    assert e.reg.get(e.tenant_id).discord_id is None


def test_the_words() -> None:
    assert all(asks_for_discord(t) for t in ("Discord", "I'd like to move to Discord", "can we talk on discord instead?", "channel discord"))
    assert not any(asks_for_discord(t) for t in ("I don't want to use discord", "my friends on discord are nice", "hello", "", None))
    assert code_in("code: abcde fghjk") == "ABCDE-FGHJK" and code_in("ABCDEFGHJK") == "ABCDE-FGHJK"
    assert code_in("hello") is None and code_in("my code is ABCDE-FGHJK and more") is None
