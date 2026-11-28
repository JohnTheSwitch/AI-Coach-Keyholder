"""The Chaster channel in full (owner, 2026-11-15/28): buttons become numbered options, a typed answer presses the same facade as the
Discord button, as that user; a known user's Chaster message is handled like a Discord DM. No network."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from application.models import ActionSpec, OutgoingMessage
from messaging.typed_actions import ActionDispatcher, TypedActions, render_options
from tests.lines.test_lines import core

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
ID = "0e7c1f2a-1111-4222-8333-944455556666"


def actions():
    return (ActionSpec(action_id=f"temptation:accept:{ID}", label="Accept"), ActionSpec(action_id=f"obedience:later:{ID}", label="Someone's around"))


def test_options_are_listed_and_a_number_picks_one(tmp_path) -> None:
    t = TypedActions(core(tmp_path))
    text = t.offer("u", "Temptation: ...", actions(), NOW)
    assert text.endswith("Answer with the number:\n1 = Accept\n2 = Someone's around")
    assert t.match("u", "2", NOW) == f"obedience:later:{ID}"
    assert t.match("u", "1", NOW) is None                                  # used up: one answer per message


def test_the_words_pick_too_and_old_options_expire(tmp_path) -> None:
    t = TypedActions(core(tmp_path))
    t.offer("u", "x", actions(), NOW)
    assert t.match("other", "1", NOW) is None                              # someone else's options are never his
    assert t.match("u", "accept.", NOW) == f"temptation:accept:{ID}"
    t.offer("u", "x", actions(), NOW)
    assert t.match("u", "1", NOW + timedelta(hours=25)) is None
    assert t.match("u", "hello there", NOW) is None


def test_the_newest_message_replaces_the_options(tmp_path) -> None:
    t = TypedActions(core(tmp_path))
    t.offer("u", "a", actions(), NOW)
    t.offer("u", "b", (ActionSpec(action_id=f"board:take:{ID}", label="Take 1"),), NOW)
    assert t.match("u", "2", NOW) is None and t.match("u", "1", NOW) == f"board:take:{ID}"


def test_no_actions_no_options() -> None:
    assert render_options("plain", ()) == "plain"


def test_a_typed_answer_presses_the_same_facade_as_that_user() -> None:
    calls = []

    class Facade:
        def press(self, *, discord_user_id, action, ident):
            calls.append((discord_user_id, action, ident))
            return OutgoingMessage(text="Accepted.", actions=(ActionSpec(action_id=f"temptation:toy:{ID}", label="It's in: run it"),))

    d = ActionDispatcher(lambda: {"temptation": Facade()})
    reply = d.press("user-1", f"temptation:accept:{ID}")
    assert calls == [("internal:user-1", "accept", ID)] and reply.text == "Accepted." and reply.actions
    assert d.press("user-1", "nonsense").text == "That option can't be chosen here."
    assert d.press("user-1", f"lines:x:{ID}").text == "This isn't available right now."


def test_an_internal_press_resolves_only_a_real_user(tmp_path) -> None:
    from system.dm_actions import discord_user_resolver
    db = core(tmp_path)
    with db.raw_connection() as conn:
        conn.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES ('user-1', '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')")
        conn.commit()
    resolve = discord_user_resolver(db)
    assert resolve("internal:user-1") == "user-1" and resolve("internal:nobody") is None


def test_a_notice_for_a_chaster_reader_goes_there_with_options(tmp_path) -> None:
    from messaging.models import ChannelType
    from notifications.delivery import NotificationDelivery
    from notifications.queue import DeliveryResult, Notification

    sent = []

    class Router:
        def channel_for(self, user_id):
            return ChannelType.CHASTER

        async def send_to_user(self, user_id, content):
            sent.append((user_id, content))
            return True

    class Discord:
        async def send_outcome(self, *a, **k):
            raise AssertionError("never Discord for a Chaster reader")

    t = TypedActions(core(tmp_path))
    delivery = NotificationDelivery(discord=Discord(), discord_id_for=lambda u: "1", router=Router(), typed=t, now=lambda: NOW)
    n = Notification(id="n", user_id="u", kind="temptation", text="Temptation: ...", embed=None, actions=actions(), immediate=True, attempts=0)
    assert asyncio.run(delivery(n)) is DeliveryResult.DELIVERED
    assert sent[0][1].endswith("2 = Someone's around") and t.match("u", "1", NOW) == f"temptation:accept:{ID}"



def test_a_chaster_exchange_is_logged_like_a_dm(tmp_path) -> None:
    """Owner, 2026-11-28: "they are logged, so I can use them to make the system better"."""
    from database.database import Database
    from messaging.chaster_log import log_chaster_exchange
    c = core(tmp_path)
    db = Database(c.db_path, core=c)
    log_chaster_exchange(db, now=NOW, text="hello", reply="Hi.", conversation_id="c1", message_id="m1")
    with c.transaction() as tx:
        rows = tx.fetch_all("SELECT role, content, discord_channel_id FROM conversation_messages ORDER BY rowid")
    assert [(r["role"], r["content"], r["discord_channel_id"]) for r in rows] == [("user", "hello", "chaster:c1"), ("assistant", "Hi.", "chaster:c1")]
