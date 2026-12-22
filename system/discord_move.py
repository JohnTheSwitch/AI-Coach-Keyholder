"""
system/discord_move.py

D275 (owner, 2026-12-23: "offer a wearer who joined over Chaster to continue the lock on Discord"): a wearer who
joined over Chaster continues the same lock on Discord. Nothing starts over: the same tenant, the same database, the same user.

1. They say yes to the offer, or ask for Discord in their own words, in their Chaster chat. They get a one-time code and two links.
2. They send the code to the bot on Discord. Only that proves the Discord account is theirs; until then nothing changes.
3. The registry ties the Discord account to their tenant, and the next build of their runtime (`settle`) links it to their existing user and
   sends their messages to Discord. Their Chaster chat stays readable: whatever they write there still counts and is answered there.

The app is installed to their own account (Discord's user install), so no shared server is needed.
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta
from typing import Callable

from application.models import ActionSpec

__all__ = ["CODE_VALID", "OFFER", "OFFER_ACTIONS", "DiscordMoveDm", "TEXTS", "code_in", "directions", "asks_for_discord", "settle"]

CODE_VALID = timedelta(hours=24)
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"            # no 0/O, 1/I/L
_LENGTH = 10
_CODE = re.compile(rf"^\W*(?:code\W+)?([{_ALPHABET}]{{5}})[\s-]?([{_ALPHABET}]{{5}})\W*$", re.IGNORECASE)
_WANTS = re.compile(r"\b(?:move|moving|switch|continue|change|go|use|talk|chat|text|write)\b.{0,40}\bdiscord\b", re.IGNORECASE | re.DOTALL)
_NOT = re.compile(r"\b(?:not|no|never|don'?t|won'?t|can'?t|stay|without|instead of discord|from discord)\b", re.IGNORECASE)

OFFER = ("You can carry on with me on Discord if you like. It's the same lock and nothing starts over: your tasks, your tokens and everything "
         "we've said come with you. There you get buttons instead of numbers, picture cards, and quicker answers. "
         "Chaster keeps holding your lock, and you can come back here any time. Would you like to move?")
OFFER_ACTIONS = (ActionSpec(action_id="discord:yes:move", label="Yes, move me to Discord"),
                 ActionSpec(action_id="discord:no:move", label="No, I'll stay here"))

TEXTS = {
    "directions": ("Three steps, and nothing changes until the last one:\n"
                   "1. Open {install} and choose \"Add to My Apps\".\n"
                   "2. Open {profile} and press Message.\n"
                   "3. Send me this code there: {code}\n\n"
                   "It works once, for 24 hours, and only for you, so don't share it."),
    "stay": "Then we stay here. If you change your mind, just tell me you want to move to Discord.",
    "already": "You're on Discord with me already.",
    "unavailable": "Discord isn't ready for you just now. Nothing changed, we carry on here.",
    "wrong": "I don't know that code, or it has run out. Tell me in Chaster that you want to move to Discord and I'll give you a new one.",
    "moved": ("There you are. Everything came with you: your lock, your tasks and your history. My messages arrive here from now on.\n\n"
              "Your lock itself stays in Chaster, and anything you write there still reaches me. To get my messages there again: `channel chaster`."),
}


def new_code() -> str:
    raw = "".join(secrets.choice(_ALPHABET) for _ in range(_LENGTH))
    return f"{raw[:5]}-{raw[5:]}"


def code_in(text: str | None) -> str | None:
    """The code in a message that is nothing but a code, in the form it was given out; else None."""
    m = _CODE.match((text or "").strip()[:60])
    return None if m is None else f"{m[1]}-{m[2]}".upper()


def asks_for_discord(text: str | None) -> bool:
    """A short wish to talk on Discord. A wrong guess costs nothing: they only get the directions."""
    said = (text or "").strip()
    if said.lower() in ("discord", "channel discord", "move to discord"):
        return True
    return len(said.split()) <= 14 and _WANTS.search(said) is not None and _NOT.search(said) is None


def directions(registry, tenant_id: str, *, app_id: str | None, now: datetime) -> str:
    tenant = registry.get(tenant_id)
    if tenant is None or not tenant.is_managed or tenant.is_tenant_zero or not tenant.chaster_account_id or not app_id:
        return TEXTS["unavailable"]
    if tenant.discord_id:
        return TEXTS["already"]
    code = new_code()
    if not registry.open_discord_move(tenant_id, code=code, expires_at=now + CODE_VALID, now=now):
        return TEXTS["unavailable"]
    return TEXTS["directions"].format(
        install=f"https://discord.com/oauth2/authorize?client_id={app_id}&scope=applications.commands&integration_type=1",
        profile=f"https://discord.com/users/{app_id}", code=code)


class DiscordMoveDm:
    """The two answers to the offer (`discord:yes:move`, `discord:no:move`)."""

    def __init__(self, registry, tenant_id: str, *, app_id: Callable[[], str | None], now: Callable[[], datetime]) -> None:
        self._registry, self._tenant_id, self._app_id, self._now = registry, tenant_id, app_id, now

    def press(self, *, discord_user_id: str, action: str, ident: str) -> str:
        if action != "yes":
            return TEXTS["stay"]
        return directions(self._registry, self._tenant_id, app_id=self._app_id(), now=self._now())


def settle(routes, wearer_id: str, now: datetime) -> bool:
    """Once, at the first build after the move: messages go to Discord, and the Chaster conversation stays readable. Later changes of theirs
    (`channel chaster`) are left alone, because the readable conversation is then already kept."""
    if routes.get_reading_conversation(wearer_id) is not None:
        return False
    conversation = routes.get_route(wearer_id).chaster_conversation_id
    if not conversation:
        return False
    routes.keep_reading(wearer_id, conversation, now)
    routes.clear_route(user_id=wearer_id)
    return True
