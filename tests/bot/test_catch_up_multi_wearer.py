"""Live, 2026-12-10: multi-wearer was turned on, and from then on nothing sent while the PC was off was caught up; a message with only a picture
(a Sleep Score or Duolingo screenshot) never was, on either path. No network, no live Discord."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from tests.bot.test_catch_up_after_downtime import History, _offline, _sent_at
from tests.bot.test_discord_bot import FIXED_TIME, _complete_onboarding, _fake_dm_message, _run, bot, config, core  # noqa: F401
from tests.system.test_tenant_gateway import NOW, OWNER_DISCORD, TestBotWiring, g, run  # noqa: F401

PICTURE = SimpleNamespace(content_type="image/png", size=10, read=AsyncMock(return_value=b"png"))


def _setup(g, histories):  # noqa: F811
    bot, message = TestBotWiring()._bot(g)  # noqa: F811
    bot.platform = SimpleNamespace(registry=g.registry, tenant_dir=g.w.factory.tenant_dir if hasattr(g.w.factory, "tenant_dir") else None)

    async def fetch(discord_id):
        channel = Mock()
        channel.history = History(histories.get(str(discord_id), []))
        return Mock(dm_channel=channel)

    bot.fetch_user = fetch
    return bot, message


def test_the_owners_missed_messages_are_handled_once_at_the_time_they_were_sent(g) -> None:  # noqa: F811
    histories: dict = {}
    bot, message = _setup(g, histories)  # noqa: F811
    run(bot.on_message(message(OWNER_DISCORD, "before", mid=10)))
    missed = _sent_at(message(OWNER_DISCORD, "", mid=20), NOW - timedelta(hours=8))
    missed.attachments = [PICTURE]
    empty = _sent_at(message(OWNER_DISCORD, "", mid=21), NOW - timedelta(hours=7))
    histories[OWNER_DISCORD] = [missed, empty]
    seen = []
    handler = g.gateway._zero_handler
    g.gateway._zero_handler = lambda incoming: (seen.append(incoming), handler(incoming))[1]
    run(bot._replay_missed_dms())
    run(bot._replay_missed_dms())                                                          # a reconnect never answers it again
    assert [(i.images, i.received_at) for i in seen] == [((b"png",), NOW - timedelta(hours=8))]
    assert "while I was offline" not in missed.channel.send.await_args.args[0] and not empty.channel.send.called


def test_each_wearer_is_caught_up_from_their_own_last_message(g) -> None:  # noqa: F811
    tenant = g.member()
    histories: dict = {}
    bot, message = _setup(g, histories)  # noqa: F811
    run(bot.on_message(message("2000002", "before", mid=10)))
    run(bot.on_message(message(OWNER_DISCORD, "owner, later", mid=90)))
    path = g.supervisor.runtimes[tenant.id].db_path
    bot.platform.tenant_dir = path.parent
    assert sorted(bot._replay_accounts()) == sorted([("2000002", 10), (OWNER_DISCORD, 90)])
    missed = _sent_at(message("2000002", "help", mid=20), NOW - timedelta(hours=2))
    histories["2000002"] = [missed]
    run(bot._replay_missed_dms())
    assert "while I was offline" not in missed.channel.send.await_args.args[0]
    logged = TestBotWiring()._logged
    assert "help" in logged(g.supervisor.runtimes[tenant.id].core) and "help" not in logged(g.w.main)


def test_a_picture_without_text_is_caught_up_without_multi_wearer_too(bot) -> None:  # noqa: F811
    _complete_onboarding(bot)
    missed = _sent_at(_fake_dm_message("", message_id=500), FIXED_TIME - timedelta(hours=1))
    missed.attachments = [PICTURE]
    nothing = _sent_at(_fake_dm_message("", message_id=501), FIXED_TIME - timedelta(hours=1))
    nothing.attachments = []
    _offline(bot, [missed, nothing])
    _run(bot._replay_missed_dms())
    assert missed.channel.send.called and not nothing.channel.send.called
