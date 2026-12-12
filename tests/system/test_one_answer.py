"""D189 (owner, 2026-12-12: "does the bot every single time answer exactly the number of messages it received?"). Messages that come together get one answer
from the model; code still answers each. Invented wearer and texts; the fake model answers "a reply"."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

from system.tenant_loops import TenantLoopSupervisor
from tests.system.test_chaster_wearer_e2e import ACCOUNT, CONV, E2E
from tests.system.test_tenant_factory import NOW


def ready(tmp_path):
    e = E2E(tmp_path)
    e.say("hi")
    for answer in ("english", "neutral", "alex"):
        e.say(answer)
    engine = e.runtime.application_service._conversation_engine
    real, e.asked = engine.generate_response, []
    engine.generate_response = lambda **kw: (e.asked.append(kw["current_user_message"]), real(**kw))[1]
    return e


def poll(e, *texts) -> list[str]:
    before, page = len(e.conv.sent), []
    for i, text in enumerate(texts):
        e.n += 1
        page.append({"_id": f"m{e.n}", "user": ACCOUNT, "message": text, "type": "message",
                     "createdAt": (NOW + timedelta(minutes=e.n, seconds=i)).isoformat().replace("+00:00", "Z")})
    e.conv.pages[CONV] = page
    supervisor = TenantLoopSupervisor(registry=SimpleNamespace(is_managed=lambda t: True), factory=None, interval_seconds=1)
    asyncio.run(supervisor._poll_chat(e.runtime))
    return [s[1] for s in e.conv.sent[before:]]


def test_two_messages_of_one_poll_get_one_answer(tmp_path) -> None:
    e = ready(tmp_path)
    sent = poll(e, "Long day at work today", "(that should read 'long week')")
    assert sent == ["a reply"]
    assert e.asked == ["Long day at work today\n\n(that should read 'long week')"]
    assert poll(e, "And now?") == ["a reply"] and e.asked[-1] == "And now?"           # nothing left over


def test_a_command_at_the_end_is_answered_and_the_talk_before_it_too(tmp_path) -> None:
    e = ready(tmp_path)
    [sent] = poll(e, "Long day at work today", "features")
    assert "a reply" in sent and sent.index("a reply") > 0 and e.asked == ["Long day at work today"]


def test_a_single_message_is_answered_as_before(tmp_path) -> None:
    e = ready(tmp_path)
    assert poll(e, "hello there") == ["a reply"] and e.asked == ["hello there"]


def test_discord_waits_until_they_stop_writing(monkeypatch) -> None:
    import bot.discord_bot as db
    from application.models import more_follows
    monkeypatch.setattr(db, "GATHER_STEP", 0.01)
    monkeypatch.setattr(db, "GATHER_QUIET", 0.05)
    handled = []

    async def handle(message, *, received_at, late=False):
        handled.append((message.id, more_follows.get()))

    me = SimpleNamespace(_gathered={}, _gathering=set(), _last_in={}, _typing_at={}, gateway=object(), _on_message_via_gateway=handle)
    me._handle_batch = lambda batch, late=False: db.CoachKeyholderBot._handle_batch(me, batch, late=late)
    author = SimpleNamespace(id=7)

    async def scenario():
        first = asyncio.create_task(db.CoachKeyholderBot._gather(me, SimpleNamespace(id=1, author=author), NOW))
        await asyncio.sleep(0.02)
        await db.CoachKeyholderBot._gather(me, SimpleNamespace(id=2, author=author), NOW)     # joins the batch that waits
        await first

    asyncio.run(scenario())
    assert handled == [(1, True), (2, False)] and me._gathering == set()
