"""D117 (owner, 2026-12-05): Chaster chat gets the cards and charts as pictures, and a reply's follow-ups and all their buttons. No network."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from application.models import ActionSpec, EmbedField, EmbedSpec, OutgoingMessage
from chaster.conversation_client import FILES_UPLOAD_URL, MAX_PICTURE_BYTES, ChasterConversationClient
from chaster.lock_client import ChasterLockApiError
from infrastructure.clock import FrozenClock
from messaging.chaster_adapter import CHASTER_CHUNK_CHARS, ChasterMessagingAdapter
from messaging.chaster_reply import MAX_PICTURES, ChasterReply, chaster_reply, chaster_text
from messaging.models import ChannelType, UnifiedMessage
from messaging.router import MessageRouter
from notifications.delivery import NotificationDelivery
from notifications.queue import Notification

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
PNG = b"\x89PNG-card"


def resp(body, status=201):
    r = MagicMock(status_code=status)
    r.json.return_value = body
    return r


# ---------------------------------------------------------------------------------------------- the client

class TestUpload:
    def test_the_pictures_go_as_multipart_files_for_messaging_and_the_token_comes_back(self) -> None:
        with patch("requests.Session.send", return_value=resp({"token": "att-1"})) as send:
            token = ChasterConversationClient().upload_pictures(access_token="tok", pictures=(PNG, PNG + b"2"))
        p = send.call_args.args[0]
        assert token == "att-1" and p.method == "POST" and p.url == FILES_UPLOAD_URL
        assert p.headers["Content-Type"].startswith("multipart/form-data") and p.headers["Authorization"] == "Bearer tok"
        assert p.body.count(b'name="files"') == 2 and b'name="type"' in p.body and b"messaging" in p.body and PNG in p.body

    def test_send_carries_the_attachment_token_only_when_there_is_one(self) -> None:
        with patch("requests.Session.send", return_value=resp({"_id": "m1"})) as send:
            ChasterConversationClient().send_message(access_token="t", conversation_id="c", message="hi", attachments="att-1")
            assert json.loads(send.call_args.args[0].body) == {"message": "hi", "attachments": "att-1"}
            ChasterConversationClient().send_message(access_token="t", conversation_id="c", message="hi")
            assert json.loads(send.call_args.args[0].body) == {"message": "hi"}

    def test_refusals(self) -> None:
        c = ChasterConversationClient()
        for bad in ((), (b"",), (b"x" * (MAX_PICTURE_BYTES + 1),)):
            with pytest.raises(ValueError):
                c.upload_pictures(access_token="t", pictures=bad)
        with patch("requests.Session.send", return_value=resp({})):
            with pytest.raises(ChasterLockApiError):
                c.upload_pictures(access_token="t", pictures=(PNG,))
        with patch("requests.Session.send", return_value=resp({}, 413)):
            with pytest.raises(ChasterLockApiError) as e:
                c.upload_pictures(access_token="tok", pictures=(PNG,))
        assert e.value.status_code == 413 and "tok" not in str(e.value)


# ---------------------------------------------------------------------------------------------- the adapter

class FakeClient:
    def __init__(self, *, upload_fails: bool = False) -> None:
        self.sent: list[tuple[str, str, str | None]] = []
        self.uploads: list[tuple[bytes, ...]] = []
        self.upload_fails = upload_fails

    def upload_pictures(self, *, access_token, pictures):
        if self.upload_fails:
            raise ChasterLockApiError("x", status_code=500)
        self.uploads.append(tuple(pictures))
        return f"att-{len(self.uploads)}"

    def send_message(self, *, access_token, conversation_id, message, attachments=None):
        self.sent.append((conversation_id, message, attachments))
        return {"_id": "m"}


class TextOnlyClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send_message(self, *, access_token, conversation_id, message):      # an older client: no attachments at all
        self.sent.append((conversation_id, message))
        return {"_id": "m"}


class Tokens:
    def call_with_token(self, user_id, *, now, operation):
        return operation("tok")


def adapter(client, handler=None) -> ChasterMessagingAdapter:
    connections = SimpleNamespace(get=lambda user_id: SimpleNamespace(granted_scopes=("locks", "messaging")))
    return ChasterMessagingAdapter(token_manager=Tokens(), client=client, connections=connections, bot_user_id="bot", clock=FrozenClock(NOW),
                                   handler=handler)


class TestAdapter:
    def test_the_pictures_are_uploaded_once_and_go_with_the_first_chunk(self) -> None:
        c = FakeClient()
        long_text = "a" * (CHASTER_CHUNK_CHARS + 10)
        assert adapter(c).send_now("conv", long_text, pictures=(PNG,)) is True
        assert c.uploads == [(PNG,)] and [s[2] for s in c.sent] == ["att-1", None]

    def test_a_server_error_is_tried_once_more(self, monkeypatch) -> None:
        import messaging.chaster_adapter as m
        monkeypatch.setattr(m, "UPLOAD_RETRY_SECONDS", 0)
        c, fails = FakeClient(), [True]
        real = c.upload_pictures

        def once_failing(**kw):
            if fails and fails.pop():
                raise ChasterLockApiError("x", status_code=500)
            return real(**kw)
        c.upload_pictures = once_failing
        assert adapter(c).send_now("conv", "Your week", pictures=(PNG,)) is True and c.sent == [("conv", "Your week", "att-1")]

    def test_a_failed_upload_still_sends_the_text(self, monkeypatch) -> None:
        import messaging.chaster_adapter as m
        monkeypatch.setattr(m, "UPLOAD_RETRY_SECONDS", 0)
        c = FakeClient(upload_fails=True)
        assert asyncio.run(adapter(c).send_message("conv", "Your week", pictures=(PNG,))) is True
        assert c.sent == [("conv", "Your week", None)]

    def test_a_client_without_uploads_and_a_send_without_pictures_are_text_only(self) -> None:
        old = TextOnlyClient()
        assert adapter(old).send_now("conv", "hi", pictures=(PNG,)) is True and old.sent == [("conv", "hi")]
        c = FakeClient()
        assert adapter(c).send_now("conv", "hi") is True and c.uploads == [] and c.sent == [("conv", "hi", None)]

    def test_a_rich_reply_answers_in_the_same_conversation_with_its_pictures(self) -> None:
        c = FakeClient()

        async def handler(_m):
            return ChasterReply(text="Your week", pictures=(PNG,))

        a = adapter(c, handler)
        message = a.unify(user_id="u", conversation_id="conv-9", message={"_id": "m1", "message": "weekly review"})
        asyncio.run(a.handle_incoming_message(message))
        assert c.sent == [("conv-9", "Your week", "att-1")]

        async def plain(_m):
            return ChasterReply(text="Just text")

        b = adapter(c, plain)
        asyncio.run(b.handle_incoming_message(b.unify(user_id="u", conversation_id="conv-9", message={"_id": "m2", "message": "x"})))
        assert c.sent[-1] == ("conv-9", "Just text", None)


# ---------------------------------------------------------------------------------------------- the router

class Recorder:
    def __init__(self, channel) -> None:
        self.channel_type = channel
        self.calls: list[tuple] = []

    async def send_message(self, target, content, **kw):
        self.calls.append((target, content, kw))
        return True


class Routes:
    def __init__(self, channel) -> None:
        self.channel = channel

    def get_route(self, user_id, lock_id):
        return SimpleNamespace(channel=self.channel, chaster_conversation_id="conv")

    def discord_id_for(self, user_id):
        return "123"


def test_the_router_gives_pictures_to_chaster_only() -> None:
    chaster, discord = Recorder(ChannelType.CHASTER), Recorder(ChannelType.DISCORD)
    assert asyncio.run(MessageRouter(routes=Routes(ChannelType.CHASTER), adapters=[chaster, discord]).send_to_user("u", "hi", pictures=(PNG,)))
    assert chaster.calls == [("conv", "hi", {"pictures": (PNG,)})]
    assert asyncio.run(MessageRouter(routes=Routes(ChannelType.DISCORD), adapters=[chaster, discord]).send_to_user("u", "hi", pictures=(PNG,)))
    assert discord.calls == [("123", "hi", {})]


# ---------------------------------------------------------------------------------------------- one reply = one Chaster message

class Typed:
    def __init__(self) -> None:
        self.offered: list[tuple] = []

    def offer(self, user_id, text, actions, now):
        from messaging.typed_actions import render_options
        self.offered.append(tuple(a.action_id for a in actions or ()))
        return render_options(text, tuple(actions or ()))


def test_follow_ups_their_buttons_fields_and_cards_go_in_one_message() -> None:
    a1 = ActionSpec(action_id="training:done:" + "1" * 36, label="Done")
    a2 = ActionSpec(action_id="training:skip:" + "2" * 36, label="Skip")
    card = {"type": "week"}
    out = OutgoingMessage(text="Your week was good.", embed=EmbedSpec(title="Week", description="x", card=card,
                                                                     fields=(EmbedField(name="Tokens", value="2.5"),)), actions=(a1,),
                          followups=(OutgoingMessage(text="Today's workout: legs.", actions=(a1, a2)),))
    typed = Typed()
    drawn: list[dict] = []
    reply = chaster_reply(out, typed=typed, user_id="u", now=NOW, picture_for=lambda c: drawn.append(c) or PNG)
    assert reply.pictures == (PNG,) and drawn == [card]
    assert reply.text.startswith("Your week was good.\nTokens: 2.5\n\nToday's workout: legs.")
    assert "1 = Done" in reply.text and "2 = Skip" in reply.text and typed.offered == [(a1.action_id, a2.action_id)]


def test_nothing_to_say_and_cards_that_cannot_be_drawn() -> None:
    assert chaster_reply(None, typed=Typed(), user_id="u", now=NOW) is None
    assert chaster_reply(OutgoingMessage(text="  "), typed=Typed(), user_id="u", now=NOW) is None
    embeds = tuple(OutgoingMessage(text=f"t{i}", embed=EmbedSpec(title="x", card={"type": "task"})) for i in range(6))
    many = OutgoingMessage(text="first", followups=embeds)
    assert len(chaster_reply(many, typed=Typed(), user_id="u", now=NOW, picture_for=lambda c: PNG).pictures) == MAX_PICTURES

    def broken(_c):
        raise RuntimeError("no font")

    reply = chaster_reply(OutgoingMessage(text="hi", embed=EmbedSpec(title="x", card={"type": "task"})), typed=Typed(), user_id="u",
                          now=NOW, picture_for=broken)
    assert reply == ChasterReply(text="hi", pictures=())
    assert chaster_text("Lock: abc", EmbedSpec(title="x", fields=(EmbedField(name="Lock", value="abc"),))) == "Lock: abc"


# ---------------------------------------------------------------------------------------------- notices in Chaster chat

class ChasterRouter:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    def channel_for(self, user_id):
        return ChannelType.CHASTER

    async def send_to_user(self, user_id, text, **kw):
        self.sent.append((user_id, text, kw))
        return True


def notice(**kw) -> Notification:
    base = dict(id="n1", user_id="u", kind="weekly_review", text="Your week.", actions=(), embed=None, immediate=False, attempts=0)
    base.update(kw)
    return Notification(**base)


def deliver(n: Notification, *, style_for=None):
    router = ChasterRouter()
    d = NotificationDelivery(discord=None, discord_id_for=lambda u: None, router=router, typed=Typed(), now=lambda: NOW,
                             style_for=style_for, picture_for=lambda card: PNG if card else None)
    asyncio.run(d(n))
    return router.sent


def test_a_notice_with_a_card_reaches_chaster_chat_as_a_picture() -> None:
    week = deliver(notice(embed=EmbedSpec(title="Your week", description="Your week.", card={"type": "week"},
                                          fields=(EmbedField(name="Training", value="2 of 3"),))))
    assert week == [("u", "Your week.\nTraining: 2 of 3", {"pictures": (PNG,)})]
    from visuals.style import style_for
    task = deliver(notice(kind="obedience_task", text="Your task: show your lockbox.",
                          actions=(ActionSpec(action_id="obedience:done:" + "3" * 36, label="Done"),)), style_for=style_for)
    assert task[0][2] == {"pictures": (PNG,)} and "1 = Done" in task[0][1]
    plain = deliver(notice(kind="reminder", text="Drink water."), style_for=style_for)
    assert plain == [("u", "Drink water.", {})]
