"""Live, 2026-12-05 10:02: a pasted bearer token was stored, logged and given to the model. Now code answers and nothing keeps it."""
from __future__ import annotations

import pathlib

import pytest

from application.secret_text import KEPT_INSTEAD, SECRET_REPLY, looks_like_secret
from tests.application.test_service import _complete_onboarding, _incoming, core, service  # noqa: F401  (fixtures)

FAKE = "Xq7" + "aB3dE5fG7hJ9kL2mN4pQ6rS8tU" + "0vW"                    # made up for the test: mixed case with digits, 32 chars


@pytest.mark.parametrize("text", [
    f"Header key: Authorization / Header value: Bearer {FAKE}", f"bearer {FAKE[:20]}", FAKE, f"my token: {FAKE}",
    "password: hunter22", "sk-" + "a1" * 12, "ghp_" + "Ab1" * 11,
])
def test_what_counts_as_a_secret(text) -> None:
    assert looks_like_secret(text)


@pytest.mark.parametrize("text", [
    "I wanna workout today", "lock 6b0a91cff744ac51d563aa18", "8f295e28-d129-45cd-9a90-2017f5d63318",
    "https://chaster.app/locks/6b0a91cff744ac51d563aa18", f"https://example.com/a/{FAKE}", "Can I get a hygiene opening", "", None,
    "I have a date today", "My password manager is full lol",
])
def test_ordinary_messages_are_not(text) -> None:
    assert not looks_like_secret(text)


def test_the_model_never_sees_it(service) -> None:  # noqa: F811
    _complete_onboarding(service)
    asked = []
    service.conversation_engine = type("Spy", (), {"__getattr__": lambda self, name: (lambda *a, **k: asked.append(name))})()
    out = service.handle_message(_incoming(f"Bearer {FAKE}"))
    assert out.text == SECRET_REPLY and asked == [] and FAKE not in out.text


def test_every_place_that_stores_a_dm_uses_the_kept_copy() -> None:
    root = pathlib.Path(__file__).resolve().parents[2]
    bot = (root / "bot" / "discord_bot.py").read_text(encoding="utf-8")
    assert "MessageRole.USER, message.content" not in bot and 'conversation_log("In.", message.content' not in bot
    assert bot.count("MessageRole.USER, kept") == 2
    assert "content=kept" in (root / "messaging" / "chaster_log.py").read_text(encoding="utf-8")
    assert KEPT_INSTEAD.startswith("[")
