"""D179 (live, 2026-12-11): "What?" right after a fixed reply was answered as if that reply had never been sent: the model sees only its own words."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N

from application.models import ActionSpec, OutgoingMessage
from application.service import CODE_SAID_FOR, ApplicationService

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


def service(*replies) -> ApplicationService:
    s = ApplicationService.__new__(ApplicationService)
    s._code_said, waiting = {}, list(replies)
    s._reply_for = lambda user, incoming: waiting.pop(0)
    return s


def said(s, at=NOW) -> str | None:
    return s._just_said("u", at)


def test_a_fixed_reply_is_known_to_the_next_message_only() -> None:
    s = service(OutgoingMessage(text="Ask properly."), OutgoingMessage(text="I meant: say please.", from_model=True))
    assert said(s) is None
    s._handle_for(N(id="u"), N(received_at=NOW))
    assert '"Ask properly."' in said(s) and s._just_said("somebody else", NOW) is None and said(s, NOW + CODE_SAID_FOR + timedelta(seconds=1)) is None
    s._handle_for(N(id="u"), N(received_at=NOW))
    assert said(s) is None


def test_cards_and_long_texts_are_not() -> None:
    for reply in (OutgoingMessage(text="x" * 301), OutgoingMessage(text="Card", embed=object()), OutgoingMessage(text="Sure?", actions=(ActionSpec(action_id="a:b:c", label="Yes"),))):
        s = service(reply)
        s._handle_for(N(id="u"), N(received_at=NOW))
        assert said(s) is None
