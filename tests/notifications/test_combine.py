"""Owner, 2026-12-01 ("so many notifications from discord at the same time ... more intertwined"): a burst settles, then goes out as one message."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from application.models import ActionSpec, EmbedSpec
from notifications.combine import DIGEST, combine
from notifications.dispatcher import MAX_HOLD, NotificationDispatcher
from notifications.queue import DeliveryResult
from tests.notifications.test_queue import NOW, USER, core, queue  # noqa: F401  (fixtures)
from visuals.style import heading_for


def _put(queue, key, kind, text, now=NOW, **kw):
    queue.enqueue(user_id=USER, kind=kind, dedupe_key=key, text=text, now=now, **kw)


def _dispatcher(queue, sent):
    async def deliver(n):
        sent.append(n)
        return DeliveryResult.DELIVERED
    return NotificationDispatcher(queue, deliver=deliver, settle=timedelta(seconds=45), label_for=heading_for)


def test_a_burst_waits_for_quiet_then_goes_as_one_message(queue) -> None:
    sent = []
    d = _dispatcher(queue, sent)
    _put(queue, "a", "infraction_wearer", "It now counts as an incident.")
    assert asyncio.run(d.run_once(NOW)) == 0
    _put(queue, "b", "penalty_window", "A Penalty Window has started.")
    _put(queue, "c", "recovery_task", "Earn 2 hours.", actions=(ActionSpec(action_id="recovery:take:x", label="Take it"),))
    assert asyncio.run(d.run_once(NOW + timedelta(seconds=40))) == 0          # new rows: still settling
    assert asyncio.run(d.run_once(NOW + timedelta(seconds=90))) == 3
    assert len(sent) == 1
    msg = sent[0]
    assert msg.kind == DIGEST and [a.label for a in msg.actions] == ["Take it"]
    assert msg.text.index("It now counts") < msg.text.index("Penalty Window has started") < msg.text.index("Earn 2 hours")
    assert "**" + heading_for("recovery_task") + "**" in msg.text
    assert queue.counts() == {"delivered": 3}


def test_nothing_waits_past_the_hold(queue) -> None:
    sent = []
    d = _dispatcher(queue, sent)
    for i in range(8):
        t = NOW + timedelta(seconds=30 * i)
        _put(queue, f"k{i}", "lines", f"part {i}", now=t)
        asyncio.run(d.run_once(t))
    assert sent and sent[0].text.startswith("part 0")
    assert NOW + MAX_HOLD <= NOW + timedelta(seconds=30 * 7)


def test_an_immediate_notice_goes_at_once_and_takes_the_rest_along(queue) -> None:
    sent = []
    d = _dispatcher(queue, sent)
    _put(queue, "a", "lines", "Lines.")
    _put(queue, "b", "obedience_task", "Your task was verified.", immediate=True)
    assert asyncio.run(d.run_once(NOW)) == 2 and len(sent) == 1


def test_a_repeated_text_is_said_once_and_a_single_notice_is_unchanged(queue) -> None:
    from notifications.queue import Notification
    def n(i, text, kind="lines", embed=None):
        return Notification(id=i, user_id=USER, kind=kind, text=text, embed=embed, actions=(), immediate=False, attempts=0)
    out = combine([n("1", "Your sheet was verified."), n("2", "Your sheet was verified.")])
    assert len(out) == 1 and out[0][0].text == "Your sheet was verified." and len(out[0][1]) == 2
    single = n("3", "Alone.")
    assert combine([single]) == [(single, [single])]
    card = n("4", "x", embed=EmbedSpec(title="t"))
    assert len(combine([n("5", "a"), card, n("6", "b")])) == 2                # a stored card goes alone


def test_what_waits_for_the_end_of_quiet_hours_is_marked(queue, core) -> None:
    """D174: with nothing to send, the pass ended before it marked what it holds, and the time to explain ran out during the night."""
    from notifications.queue import get_held_keys
    d = _dispatcher(queue, [])
    _put(queue, "infraction:ask:1", "infraction_wearer", "What happened?")

    def held():
        with core.transaction() as tx:
            return get_held_keys(tx, "infraction:")

    asyncio.run(d.run_once(NOW))
    assert held() == set()                                                  # it only settles
    d._is_quiet = lambda now: True
    asyncio.run(d.run_once(NOW + timedelta(minutes=1)))
    assert held() == {"infraction:ask:1"}


def test_without_settle_the_dispatcher_sends_each_notice_as_before(queue) -> None:
    sent = []

    async def deliver(n):
        sent.append(n)
        return DeliveryResult.DELIVERED
    _put(queue, "a", "lines", "one")
    _put(queue, "b", "lines", "two")
    assert asyncio.run(NotificationDispatcher(queue, deliver=deliver).run_once(NOW)) == 2 and len(sent) == 2


def test_a_verdict_is_not_headed_with_a_question() -> None:
    """Live, 2026-12-01: "What happened?" over "It now counts as an incident." in a merged message."""
    from notifications.queue import Notification
    def n(i, kind, text):
        return Notification(id=i, user_id=USER, kind=kind, text=text, embed=None, actions=(), immediate=False, attempts=0)
    sent = combine([n("1", "infraction_wearer", "It now counts as an incident."), n("2", "lines", "Lines: write this.")], label_for=heading_for)[0][0]
    assert "What happened?" not in sent.text and "Your finding" in sent.text
    asked = combine([n("3", "infraction_wearer", "What happened?"), n("4", "lines", "x")], label_for=heading_for)[0][0]
    assert heading_for("infraction_wearer") in asked.text
