"""D282: the invitation asks for long-term testers; someone invited earlier sees the words they were shown."""

from datetime import timedelta
from types import SimpleNamespace

from system.tenant_gateway import D282_AT, LONG_TERM, invitation_shown, invitation_text


def test_the_invitation_asks_for_a_long_term_tester_and_still_lets_them_leave() -> None:
    text = invitation_text("Fox")
    assert LONG_TERM in text and "leave whenever you want" in text and len(text) < 2000


def test_an_earlier_invitation_keeps_its_words() -> None:
    def shown(at):
        return invitation_shown(SimpleNamespace(invited_at=at, display_name="Fox"))
    assert LONG_TERM not in shown(D282_AT - timedelta(minutes=1)) and LONG_TERM in shown(D282_AT)
