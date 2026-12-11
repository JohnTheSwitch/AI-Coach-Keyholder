"""
bot/typing_pause.py

D183 (owner, 2026-12-11: "smoother and more believable"): while a reply is being written, Discord shows "is typing", and a reply of the model doesn't appear faster than a
person could type a short text. Fixed answers and buttons come at once. Never in the way: without a working indicator the reply simply goes out.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.bot")

__all__ = ["typing_in", "typing_pause", "LONGEST_PAUSE"]

LONGEST_PAUSE = 4.0                    # seconds from the message to the reply, the model's own time included
_READ, _PER_CHARACTER = 0.9, 1 / 70


def typing_pause(text: str, spent: float) -> float:
    """How long the model's reply still waits, after `spent` seconds of thinking."""
    return max(0.0, min(LONGEST_PAUSE, _READ + len(text) * _PER_CHARACTER) - spent)


@asynccontextmanager
async def typing_in(channel):
    """Shows "is typing" in `channel` and yields `hold(text)`, which waits out the pause for a model's reply."""
    began, indicator = time.monotonic(), None
    try:
        indicator = channel.typing()
        await indicator.__aenter__()
    except Exception:
        indicator = None                                        # a channel without it, or Discord refused: only cosmetic
        log_fallback(logger, "The typing indicator could not be shown; the reply goes out without it.")

    async def hold(text: str) -> None:
        if indicator is not None:
            await asyncio.sleep(typing_pause(text, time.monotonic() - began))

    try:
        yield hold
    finally:
        if indicator is not None:
            try:
                await indicator.__aexit__(None, None, None)
            except Exception:
                log_fallback(logger, "The typing indicator could not be closed.")
