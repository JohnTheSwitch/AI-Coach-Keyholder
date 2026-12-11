"""D183: "is typing" while the reply is written, and a reply that doesn't appear faster than a person types. Never in the way."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from bot import typing_pause as module
from bot.typing_pause import LONGEST_PAUSE, typing_in, typing_pause


def test_the_pause() -> None:
    assert typing_pause("", 5) == 0 and typing_pause("x" * 2000, 0) == LONGEST_PAUSE and round(typing_pause("x" * 70, 0.9), 6) == 1.0 and typing_pause("x" * 2000, 3) == LONGEST_PAUSE - 3


class Indicator:
    def __init__(self, seen, fail=False):
        self.seen, self.fail = seen, fail

    async def __aenter__(self):
        if self.fail:
            raise RuntimeError
        self.seen.append("typing")

    async def __aexit__(self, *_):
        self.seen.append("stopped")


def test_it_shows_typing_until_the_reply_is_ready(monkeypatch) -> None:
    seen, waited = [], []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(module.asyncio, "sleep", sleep)

    async def run():
        async with typing_in(SimpleNamespace(typing=lambda: Indicator(seen))) as hold:
            await hold("x" * 70)

    asyncio.run(run())
    assert seen == ["typing", "stopped"] and 1.8 < waited[0] <= 1.9


def test_without_an_indicator_the_reply_simply_goes_out() -> None:
    async def run(channel):
        async with typing_in(channel) as hold:
            await hold("x" * 2000)                                        # no wait, or this test would take seconds
            return "sent"

    assert asyncio.run(run(SimpleNamespace())) == "sent" and asyncio.run(run(SimpleNamespace(typing=lambda: Indicator([], fail=True)))) == "sent"
