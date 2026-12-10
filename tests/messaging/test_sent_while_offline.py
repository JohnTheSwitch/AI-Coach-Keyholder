"""D171 (2026-12-10): what another wearer writes over Chaster while the PC is off is read before any deadline is judged, counts at the time it was sent, and never opens a
lock hours later. No network."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

from messaging.chaster_poller import MAX_PER_POLL
from messaging.late import LATE_AFTER, NOT_OPENED, SENT_OFFLINE, moment_of, too_late_to_open
from messaging.models import ChannelType, UnifiedMessage
from system.tenant_loops import TenantLoopSupervisor
from tests.system.test_chaster_wearer_e2e import ACCOUNT, CONV, E2E, run
from tests.system.test_tenant_factory import NOW


def message(sent_at):
    return UnifiedMessage(user_id="u", channel_type=ChannelType.CHASTER, content="hi", sent_at=sent_at)


def test_the_moment_a_message_counts_at() -> None:
    sent = NOW - timedelta(hours=6)
    assert moment_of(message(sent), NOW) == (sent, True)
    assert moment_of(message(NOW - LATE_AFTER), NOW) == (NOW, False) == moment_of(message(None), NOW) == moment_of(message(NOW + timedelta(minutes=1)), NOW)


def test_only_what_could_open_a_lock_is_too_late() -> None:
    assert all(too_late_to_open(a) for a in ("exemption:p3:new", "exemption:hopen:x", "exemption:open_now:x"))
    assert not any(too_late_to_open(a) for a in ("exemption:end:x", "exemption:hcancel:x", "obedience:done:x", "infraction:health:x"))


class TestTheLoop:
    def go(self, read_ok, tries=None):
        """The order of what the loop does, until the first cycle is over."""
        done, reads = [], iter(read_ok)

        async def scenario():
            class Poller:
                read_ok = True

                def poll_once(self):
                    self.read_ok = next(reads)
                    done.append("read" if self.read_ok else "no read")
                    return ["m"] if self.read_ok else []

            class Adapter:
                async def handle_incoming_message(self, m):
                    done.append("answer")

            finished = asyncio.Event()
            loop = asyncio.get_running_loop()

            def cycle():
                done.append("deadlines")
                loop.call_soon_threadsafe(finished.set)

            registry = SimpleNamespace(is_managed=lambda t: True)
            supervisor = TenantLoopSupervisor(registry=registry, factory=None, interval_seconds=0.01)
            runtime = SimpleNamespace(tenant_id="t", cycle=cycle, notifications=None, clock=None, chat_poller=Poller(), chat_adapter=Adapter())
            task = asyncio.create_task(supervisor._run_loop(runtime, 0))
            await asyncio.wait_for(finished.wait(), 5)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        return done[:done.index("deadlines") + 1]

    def test_the_chat_is_read_before_deadlines_are_judged(self) -> None:
        assert self.go([True] * 50) == ["read", "answer", "deadlines"]

    def test_a_chat_that_cannot_be_read_yet_holds_them_for_a_while(self) -> None:
        assert self.go([False, False] + [True] * 50) == ["no read", "no read", "read", "answer", "deadlines"]
        assert self.go([False] * 50) == ["no read"] * (TenantLoopSupervisor.START_TRIES + 1) + ["deadlines"]

    def test_a_wearer_without_chaster_chat_does_not_wait(self) -> None:
        supervisor = TenantLoopSupervisor(registry=SimpleNamespace(is_managed=lambda t: True), factory=None, interval_seconds=1)
        assert asyncio.run(supervisor._poll_chat(SimpleNamespace(tenant_id="t"))) is True


class TestOverChaster:
    @pytest.fixture
    def e(self, tmp_path):
        e = E2E(tmp_path)
        e.say("hello")
        e.later = lambda hours: e.w.clock.set(NOW + timedelta(hours=hours)) if hasattr(e.w.clock, "set") else e.w.clock.advance(timedelta(hours=hours))
        return e

    def send(self, e, *texts, at) -> list[str]:
        before, page = len(e.conv.sent), []
        for i, text in enumerate(texts):
            e.n += 1
            page.append({"_id": f"m{e.n}", "user": ACCOUNT, "message": text, "type": "message", "createdAt": (at + timedelta(seconds=i)).isoformat().replace("+00:00", "Z")})
        e.conv.pages[CONV] = page
        for m in e.runtime.chat_poller.poll_once():
            run(e.runtime.chat_adapter.handle_incoming_message(m))
        return [s[1] for s in e.conv.sent[before:]]

    def spy(self, e):
        seen, service = [], e.runtime.application_service
        real = service.handle_message_as
        service.handle_message_as = lambda user, text, now, **kw: (seen.append((text, now)), real(user, text, now, **kw))[1]
        return seen

    def test_it_is_handled_at_the_time_it_was_sent_and_says_so(self, e) -> None:
        seen, sent = self.spy(e), NOW + timedelta(hours=1)
        e.later(8)
        [reply] = self.send(e, "I cleaned the kitchen, Sir", at=sent)
        assert reply.startswith(SENT_OFFLINE + "\n") and seen == [("I cleaned the kitchen, Sir", sent)]
        [reply] = self.send(e, "And the hall", at=NOW + timedelta(hours=8) - timedelta(minutes=1))
        assert SENT_OFFLINE not in reply and seen[-1] == ("And the hall", NOW + timedelta(hours=8))

    def test_a_whole_evening_of_messages_is_read(self, e) -> None:
        seen = self.spy(e)
        e.later(8)
        assert len(self.send(e, *[f"message {i}" for i in range(7)], at=NOW + timedelta(hours=1))) == 7 == len(seen) and MAX_PER_POLL >= 10

    def test_nothing_is_opened_hours_later(self, e) -> None:
        from application.models import ActionSpec
        from messaging.typed_actions import TypedActions
        seen, pressed = self.spy(e), []
        user = e.runtime.wearer_user_id
        e.runtime.dm_actions["exemption"] = SimpleNamespace(press=lambda **kw: pressed.append(kw["action"]) or "ok")
        offer = lambda: TypedActions(e.runtime.core).offer(user, "Choose", (ActionSpec(action_id="exemption:p3:new", label="Open for 3 hours"),), NOW + timedelta(minutes=30))
        offer()
        e.later(8)
        assert self.send(e, "1", at=NOW + timedelta(hours=1)) == [f"{SENT_OFFLINE}\n{NOT_OPENED}"] and pressed == [] == seen
        e.runtime.exemptions = SimpleNamespace(awaiting_reason=lambda u: True)
        assert NOT_OPENED in self.send(e, "I need to shower", at=NOW + timedelta(hours=2))[0] and seen == []

    def test_a_task_done_in_time_is_done(self, e) -> None:
        from application.models import ActionSpec
        from messaging.typed_actions import TypedActions
        user, pressed, sent = e.runtime.wearer_user_id, [], NOW + timedelta(hours=1)
        e.runtime.obedience = SimpleNamespace(press=lambda **kw: pressed.append((kw["action"], kw["row_id"], kw["now"])) or "Good.")
        TypedActions(e.runtime.core).offer(user, "Choose", (ActionSpec(action_id="obedience:done:t1", label="Done"),), NOW + timedelta(minutes=30))
        e.later(8)
        assert self.send(e, "Done", at=sent) == [f"{SENT_OFFLINE}\nGood."] and pressed == [("done", "t1", sent)]
