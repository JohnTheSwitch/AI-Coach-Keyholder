"""D193 (owner, 2026-12-12, "Why is it twice?"): a card titled like its heading gets no heading line above it. Invented text."""

from __future__ import annotations

from application.models import EmbedSpec
from bot.discord_bot import _build_discord_card


def test_no_second_heading_over_a_card_with_the_same_title() -> None:
    spec = EmbedSpec(title="🏅 Milestone", description="Two weeks in.", color="gold")
    assert _build_discord_card(spec, "🏅 Milestone").content is None
    assert _build_discord_card(spec, "⚖️ Your finding").content == "⚖️ Your finding"
    assert _build_discord_card(spec, None).content is None
