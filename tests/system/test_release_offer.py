"""D279: a due release is offered, the wearer starts it within 12 hours, and the token is spent only then. Fake transport and sender, no network."""

from __future__ import annotations

from datetime import timedelta

import pytest

from chaster_execution.models import TransportOutcome, TransportResult
from messaging.late import too_late_to_open
from release_engine.service import refund_release
from system.release_offer import GONE, HELD, LATE, NOT_NOW, OPENING, OPENS_WITHIN, RAN_OUT, SAME, START_WITHIN, STUCK, ReleaseOffers, says_dont, says_start
from tests.system.test_release_notice import Harness
from tests.system.test_release_tick import CFG, U


class Offered(Harness):
    def __init__(self, tmp_path, **kw) -> None:
        super().__init__(tmp_path, check_ins=kw.pop("check_ins", False), **kw)
        self.offers = self.task.offers = ReleaseOffers(self.core, user_id=U, local=CFG.local, now=lambda: self.now)
        self.task.notifier.offers_start = True
        self.executor.chosen_start = self.offers.just_started

    def notes(self):
        with self.core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT * FROM notifications WHERE kind = 'release' ORDER BY rowid")]

    def sent(self):
        with self.core.transaction() as tx:
            tx.execute("UPDATE notifications SET status = 'delivered', attempts = 1")

    def start(self, at):
        self.at(at)
        return self.offers.press(user_id=U, row_id=self.offers.current()["id"], action="start", now=at)

    def opened(self):
        return [c for c in self.transport.calls if c[0] == "unfreeze"]


@pytest.fixture
def o(tmp_path):
    return Offered(tmp_path)


def test_a_due_release_is_offered_and_costs_nothing_yet(o) -> None:
    target, report = o.go_to_due()
    assert "release_offered" in report.notes and o.opened() == [] and o.engine.get_balance(U) == 1
    [note] = o.notes()
    assert "Start my release" in note["text"] and CFG.local(target + START_WITHIN).strftime("%H:%M") in note["text"]
    assert "release:start:" in note["actions_json"] and o.messages() == []            # nothing says it opens now
    for minutes in (1, 60, 600):
        assert "release_offer_waits" in o.cycle(target + timedelta(minutes=minutes)).notes
    assert len(o.notes()) == 1 and o.opened() == []


@pytest.mark.parametrize("hours", [0, 4, 11])                                         # 11 hours later it is night: the hour is theirs
def test_it_opens_when_they_start_it(o, hours) -> None:
    target, _ = o.go_to_due()
    at = target + timedelta(hours=hours, minutes=5)
    assert o.start(at) == OPENING
    assert "commit:authorized" in o.cycle(at).notes
    assert len(o.opened()) == 1 and o.engine.get_balance(U) == 0 and o.offers.current() is None
    o.cycle(at + timedelta(minutes=1))
    assert len(o.opened()) == 1


def test_one_that_runs_out_keeps_the_token_and_comes_again(o) -> None:
    target, _ = o.go_to_due()
    o.sent()
    assert o.offers.press(user_id=U, row_id=o.offers.current()["id"], action="start", now=target + START_WITHIN) == GONE
    assert "release_offer_ran_out" in o.cycle(target + START_WITHIN).notes
    assert o.engine.get_balance(U) == 1 and o.opened() == [] and o.notes()[-1]["text"] == RAN_OUT
    again = o.target()
    assert again > target + START_WITHIN
    assert SAME not in o.notes()[0]["text"]
    assert "release_offered" in o.cycle(again).notes
    assert SAME in o.notes()[-1]["text"] and o.engine.get_balance(U) == 1              # D330: not an extra one


def test_a_veto_takes_the_offer_back_and_says_so(o) -> None:
    target, _ = o.go_to_due()
    o.sent()
    ident = o.offers.current()["id"]
    o.supervised = True
    o.cycle(target + timedelta(minutes=5))
    assert o.notes()[-1]["text"] == HELD
    assert o.offers.press(user_id=U, row_id=ident, action="start", now=o.now) == HELD
    assert o.opened() == [] and o.engine.get_balance(U) == 1


def test_not_while_the_lock_is_open_already(o) -> None:
    target, _ = o.go_to_due()
    o.offers.busy = lambda now: True
    assert o.start(target) == NOT_NOW and o.offers.waiting(target)


def test_a_start_that_cannot_open_is_taken_back(o) -> None:
    target, _ = o.go_to_due()
    assert o.start(target) == OPENING
    o.task.release_busy = lambda now: True
    assert "release_start_waits" in o.cycle(target + timedelta(minutes=1)).notes
    assert "release_start_taken_back" in o.cycle(target + OPENS_WITHIN + timedelta(minutes=1)).notes
    assert o.notes()[-1]["text"] == STUCK and o.offers.waiting(o.now) and o.engine.get_balance(U) == 1
    o.task.release_busy = None
    o.cycle(o.now + timedelta(minutes=1))
    assert o.opened() == []                                                            # never later by surprise


def test_the_check_in_still_comes_first(tmp_path) -> None:
    o = Offered(tmp_path, check_ins=True)
    target, report = o.go_to_due()
    assert "release_waiting_for_check_in" in report.notes and o.offers.current() is None
    [prompt] = o.messages()
    assert "you choose when your release starts" in prompt


def test_in_their_own_words(o) -> None:
    answer = o.offers.in_words(lambda *_a: "before")
    assert answer(U, "start my release", o.now) == "before"                           # nothing is offered yet
    target, _ = o.go_to_due()
    assert "ready and waits for you" in answer(U, "When will I get released?", target).text
    assert answer(U, "What's for dinner?", target) == "before" and answer("someone", "start my release", target) == "before"
    o.at(target + timedelta(hours=1))
    assert answer(U, "Start my release", target).text == LATE and o.offers.waiting(o.now)
    assert answer(U, "Yes please, start my release now", o.now).text == OPENING


@pytest.mark.parametrize("text, yes", [("start my release", True), ("Can I start my release now please?", True), ("I\u2019d like to use my release", True), ("open my release, Sir", True),
                                       ("don't start my release", False), ("when does my release start", False), ("I will start my release after dinner", False)])
def test_what_counts_as_starting(text, yes) -> None:
    assert says_start(text) is yes


@pytest.mark.parametrize("text, no", [
    ("Actually, don\u2019t start my release, I'm off to bed", True), ("Do not open the release", True), ("Start my release", False), ("Why don't you release me", False)])
def test_what_counts_as_not_starting(text, no) -> None:
    assert says_dont(text) is no


def test_not_starting_in_words_keeps_the_offer(o) -> None:
    target, _ = o.go_to_due()
    o.now = target
    said = o.offers.in_words(None)(U, "Actually, don't start my release", target)
    assert "nothing opens" in said.text and o.offers.waiting(target) and o.engine.get_balance(U) == 1


def test_a_late_typed_start_opens_nothing() -> None:
    assert too_late_to_open("release:start:abc")


def test_a_failed_opening_gives_the_token_back_and_is_offered_again(o) -> None:
    target, _ = o.go_to_due()
    o.transport.result = TransportResult(outcome=TransportOutcome.NOT_ELIGIBLE)
    o.start(target)
    o.cycle(target)
    assert o.engine.get_balance(U) == 1 and o.offers.current() is None


def test_a_release_can_be_refunded_once(o) -> None:
    target, _ = o.go_to_due()
    o.start(target)
    o.cycle(target)
    with o.core.transaction() as tx:
        release = tx.fetch_one("SELECT id FROM release_authorizations")["id"]
    assert refund_release(o.core, release_id=release, reason="they were out", now=o.now) and o.engine.get_balance(U) == 1
    assert refund_release(o.core, release_id=release, reason="again", now=o.now) is None
    assert refund_release(o.core, release_id="unknown", reason="x", now=o.now) is None


def test_time_the_bot_was_off_does_not_run_an_offer_out(o) -> None:
    """D314 (live, 2026-12-29)."""
    from infractions.signals import InfractionSignals
    target, _ = o.go_to_due()
    o.sent()
    signals = InfractionSignals.__new__(InfractionSignals)
    signals._core = o.core
    down, back = target + timedelta(hours=3), target + timedelta(hours=12, minutes=30)
    assert signals.extend_for_downtime(down_since=down, back_at=back) == 1
    assert "release_offer_waits" in o.cycle(back).notes and "release_offer_waits" in o.cycle(back + timedelta(minutes=1)).notes
    end = target + START_WITHIN + (back - down)
    told = [n for n in o.notes() if ":offer_longer:" in n["dedupe_key"]]
    assert len(told) == 1 and CFG.local(end).strftime("%H:%M on %A") in told[0]["text"] and "release:start:" in told[0]["actions_json"]
    assert o.start(back + timedelta(hours=2)) == OPENING


def test_an_offer_that_ended_before_the_bot_went_off_is_not_moved(o) -> None:
    from infractions.signals import InfractionSignals
    target, _ = o.go_to_due()
    signals = InfractionSignals.__new__(InfractionSignals)
    signals._core = o.core
    assert signals.extend_for_downtime(down_since=target + timedelta(hours=13), back_at=target + timedelta(hours=20)) == 0


@pytest.mark.parametrize("text", ["Could I use a release token tonight?", "can I spend my token, mistress?", "Can I have my release, please?"])
def test_asking_for_it_is_told_it_is_theirs_and_opens_nothing(o, text) -> None:
    target, _ = o.go_to_due()
    said = o.offers.in_words(None)(U, text, target)
    assert "yours to start" in said.text and o.offers.current()["started_at"] is None


def test_asking_without_an_offer_goes_on_to_the_rest(o) -> None:
    assert o.offers.in_words(None)(U, "May I use my release token?", o.now) is None
