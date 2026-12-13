"""D184 (owner, 2026-12-11: the larger model): loaded while the user is still typing, and a first reply that may take as long as loading takes."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import requests

from conversation_engine import ollama_adapter as module
from conversation_engine.model_types import LLMGenerationError, ModelGenerationRequest, ModelMessage, ModelMessageRole
from conversation_engine.ollama_adapter import LOADING_READ_TIMEOUT_SECONDS, STAYS_LOADED_SECONDS, OllamaConversationModel

REQUEST = ModelGenerationRequest(messages=(ModelMessage(role=ModelMessageRole.USER, content="Hi"),), max_output_characters=100)


class Response:
    status_code, headers = 200, {"Content-Type": "application/json"}

    def iter_content(self, *_a, **_k):
        yield b'{"message": {"role": "assistant", "content": "Hello."}}'

    def close(self):
        pass


@pytest.fixture
def world(monkeypatch):
    w = SimpleNamespace(now=1000.0, calls=[], fail=None)

    def post(url, *, json, timeout, **_):
        w.calls.append((json, timeout[1]))
        if w.fail is not None:
            raise w.fail
        return Response()

    monkeypatch.setattr(module.requests, "post", post)
    monkeypatch.setattr(module.time, "monotonic", lambda: w.now)
    w.model = OllamaConversationModel(host="http://localhost:1", model_name="m", num_ctx=8192)
    return w


def test_a_cold_model_gets_the_time_it_needs(world) -> None:
    world.model.generate(request=REQUEST)
    world.model.generate(request=REQUEST)
    world.now += STAYS_LOADED_SECONDS
    world.model.generate(request=REQUEST)
    assert [t for _, t in world.calls] == [LOADING_READ_TIMEOUT_SECONDS, 30.0, LOADING_READ_TIMEOUT_SECONDS]


def test_after_a_timeout_the_next_call_waits_longer(world) -> None:
    world.model.generate(request=REQUEST)
    world.fail = requests.ReadTimeout()
    with pytest.raises(LLMGenerationError):
        world.model.generate(request=REQUEST)
    world.fail = None
    world.model.generate(request=REQUEST)
    assert [t for _, t in world.calls] == [LOADING_READ_TIMEOUT_SECONDS, 30.0, LOADING_READ_TIMEOUT_SECONDS]


def test_preload_asks_nothing_and_only_when_needed(world) -> None:
    assert world.model.preload() is True and world.calls[0][0]["messages"] == [] and world.calls[0][0]["options"] == {"num_ctx": 8192}
    assert world.model.preload() is False and len(world.calls) == 1
    world.now += STAYS_LOADED_SECONDS
    world.fail = requests.ConnectionError()
    assert world.model.preload() is False                                  # never raises


def test_typing_in_a_dm_loads_the_model_once_a_minute(monkeypatch) -> None:
    import discord
    from bot import discord_bot
    from bot.discord_bot import CoachKeyholderBot
    loaded, now = [], [500.0]
    monkeypatch.setattr(discord_bot.time, "monotonic", lambda: now[0])
    bot = SimpleNamespace(chat_model=SimpleNamespace(preload=lambda: loaded.append(now[0])), user="bot", _preloaded_at=float("-inf"))
    dm = object.__new__(discord.DMChannel)

    def typing(channel, user="him"):
        asyncio.run(CoachKeyholderBot.on_typing(bot, channel, user, None))

    typing(dm), typing(dm)
    assert loaded == [500.0]
    now[0] += 61
    typing(object()), typing(dm, user="bot")
    assert loaded == [500.0]
    typing(dm)
    assert loaded == [500.0, 561.0]
    bot.chat_model = None                                                  # a cloud model has nothing to load
    now[0] += 61
    typing(dm)


def test_raw_typing_in_a_dm_is_seen_and_loads_the_model(monkeypatch) -> None:
    """D194 (live, 2026-12-12): Discord sends typing in an uncached DM only as a raw event; on_typing never ran."""
    from bot import discord_bot
    from bot.discord_bot import CoachKeyholderBot
    loaded, now = [], [500.0]
    monkeypatch.setattr(discord_bot.time, "monotonic", lambda: now[0])
    bot = SimpleNamespace(chat_model=SimpleNamespace(preload=lambda: loaded.append(now[0])), user=SimpleNamespace(id=1), _preloaded_at=float("-inf"),
                          _typing_at={})

    def typing(user_id, guild_id=None):
        asyncio.run(CoachKeyholderBot.on_raw_typing(bot, SimpleNamespace(user_id=user_id, guild_id=guild_id)))

    typing(7), typing(7)
    assert loaded == [500.0] and bot._typing_at == {7: 500.0}
    now[0] += 61
    typing(1), typing(8, guild_id=99)                                     # the bot itself, a server channel
    assert loaded == [500.0] and set(bot._typing_at) == {7}
    typing(7)
    assert loaded == [500.0, 561.0] and bot._typing_at[7] == 561.0
