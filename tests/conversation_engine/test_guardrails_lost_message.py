"""D210 (live, 2026-12-15): a wearer said his answer got an error reply; the model said "If I don't see it, then it didn't happen on my end"."""

from conversation_engine.guardrails import ENGLISH_BEHAVIOR_RULES


def test_a_lost_message_is_believed() -> None:
    assert "believe them: replies sometimes fail on this side" in ENGLISH_BEHAVIOR_RULES
    assert "Never say it didn't happen" in ENGLISH_BEHAVIOR_RULES
