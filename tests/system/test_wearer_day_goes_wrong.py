"""D174 (2026-12-11): what a rehearsal of another wearer's weekend showed. A sore shoulder, no time, a reason given without pressing a button, and a question that
comes days later all ended as a miss or with the wrong words. Invented examples; no network, no model."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from infractions.signals import SignalKind
from system.obedience_wiring import _span, _whose_day
from system.wearer_everyday import UNWELL, Everyday
from system.wearer_requests import explains, says_no_time, says_unwell
from tests.infractions.test_detectors import DOMAIN, NOW, USER, verdict
from tests.infractions.test_detectors import World as Signals
from tests.obedience.test_moved_days import DAY, Plan, insert
from tests.obedience.test_obedience import U, World

AFTERNOON = datetime(2026, 12, 5, 14, tzinfo=timezone.utc)


@pytest.mark.parametrize("text", [
    "My knee hurts today, can I skip the workout?", "I'm sick Sir", "I am feeling really unwell", "I have a migraine", "I think I pulled a muscle in my back", "My lower back is killing me",
    "I don't feel well today. Can we train tomorrow?", "my ankle is swollen", "I'm in pain"])
def test_hurt_or_ill(text) -> None:
    assert says_unwell(text)


@pytest.mark.parametrize("text", [
    "Nothing hurts, I'm ready", "My knee doesn't hurt anymore", "I'm sick of waiting", "What do I do if my knee hurts?", "My back was sore yesterday", "Do squats hurt the knees?", "Good morning Sir", ""])
def test_not_hurt(text) -> None:
    assert not says_unwell(text)


@pytest.mark.parametrize("text, wanted", [
    ("I don't have time for the workout today", True), ("I can't make it today Sir", True), ("Can I skip today's session?", True), ("Could you move the workout to tomorrow please?", True),
    ("I'm too busy today", True), ("I had a good time today", False), ("The workout was hard", False), ("What time is my workout?", False),
    ("Could I be excused from today's workout?", True), ("I'd like the session to be excused", True), ("Workouts are fine, I mean just for today", True),
    ("I enjoyed the workout today", False)])
def test_no_time(text, wanted) -> None:
    assert says_no_time(text) is wanted


@pytest.mark.parametrize("text, wanted", [
    ("Sorry, I forgot about it. Crazy day", True), ("I fell asleep on the couch", True), ("I was too busy with the garden on Friday", True), ("My bad Sir", True),
    ("Good morning Sir", False), ("Did I miss something?", False), ("The bike ride was great", False)])
def test_a_reason(text, wanted) -> None:
    assert explains(text) is wanted


def everyday(w, *, on=True) -> Everyday:
    day = Everyday(user_id=U, features=lambda *a: None, feature_on=lambda f: on and f == "workouts", own=None, schedule=None,
                   alone=SimpleNamespace(hours=SimpleNamespace(settled=lambda d: False)), local=lambda at: at)
    day.obedience, day.photos = w.tasks, lambda: False
    return day


class TestATrainingDay:
    def test_pain_ends_the_session_without_a_consequence(self, tmp_path) -> None:
        w = World(tmp_path)
        insert(w)
        assert everyday(w).answer(U, "My knee hurts, can I skip the workout?", AFTERNOON) == UNWELL
        assert (w.row()["status"], w.row()["outcome"]) == ("cancelled", "health_or_safety") and w.failures == []

    def test_before_it_was_given_too(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks._ports = replace(w.tasks._ports, training=lambda day: SimpleNamespace(key="training:upper", text="Workout done: Upper.", details="**Upper**"))
        w.tasks._training_today = lambda day: True
        assert w.tasks.rest_today(AFTERNOON) and (w.row()["status"], w.row()["outcome"]) == ("cancelled", "health_or_safety")

    def test_on_any_other_day_it_is_talk(self, tmp_path) -> None:
        w = World(tmp_path)
        assert not w.tasks.rest_today(AFTERNOON)
        insert(w, key="kink:chastity:1")
        assert not w.tasks.rest_today(AFTERNOON) and w.row()["status"] == "assigned"

    def test_no_time_offers_to_move_it(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan()
        w.tasks.training.log_in_words = lambda user_id, text, now: None
        insert(w)
        offer = everyday(w).answer(U, "I don't have time for the workout today", AFTERNOON)
        assert "I move it: no consequence" in offer.text and "lands on Monday 7 Dec" in offer.text and [a.label for a in offer.actions] == ["Move it"]
        assert w.row()["status"] == "assigned"                                          # only their button moves it
        said = w.tasks.press(user_id=U, row_id="t1", action="move", now=AFTERNOON)
        assert said.startswith("Good that you said so. No consequence") and (w.row()["status"], w.row()["outcome"]) == ("cancelled", "plans")

    def test_an_optional_session_is_left_out(self, tmp_path) -> None:
        w = World(tmp_path)
        insert(w, key="training:short:upper_short")
        offer = w.tasks.move_offer(AFTERNOON)
        assert "optional" in offer.text and not offer.actions

    def test_after_the_deadline_nothing_is_offered(self, tmp_path) -> None:
        w = World(tmp_path)
        assert w.tasks.move_offer(AFTERNOON) is None
        deadline = insert(w)
        assert w.tasks.move_offer(deadline + timedelta(minutes=1)) is None


class TestAReasonInTheirOwnWords:
    """"Sorry, I forgot" while the question is open: asked whether it is the answer, instead of a friendly reply while the twelve hours run out."""

    def ready(self, tmp_path):
        s = Signals(tmp_path)
        s.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s1", trust_domain=DOMAIN, now=NOW, detail="Friday's workout failed.",
                               wearer_text="Friday's workout failed. What happened?")
        day = Everyday(user_id=USER, features=lambda *a: None, feature_on=lambda f: False, own=None, schedule=None,
                       alone=SimpleNamespace(hours=SimpleNamespace(settled=lambda d: False)), local=lambda at: at)
        day.signals = s.signals
        return s, day

    def test_a_yes_is_the_answer(self, tmp_path) -> None:
        s, day = self.ready(tmp_path)
        asked = day.answer(USER, "Sorry, I forgot. The whole day was crazy", NOW)
        assert asked.text == "Is that your answer to this? Friday's workout failed." and [a.label for a in asked.actions][1] == "It was a health or safety need"
        assert s.status() == [("obedience_missed", "waiting")]
        s.model.replies.append(verdict("not_valid"))
        day.press(user_id=USER, row_id=asked.actions[0].action_id.split(":")[2], action="why_yes", now=NOW)
        [row] = s.q("SELECT status, explanation FROM infraction_signals")
        assert row["status"] not in ("waiting", "open") and row["explanation"] == "Sorry, I forgot. The whole day was crazy"

    def test_a_no_leaves_it_open(self, tmp_path) -> None:
        s, day = self.ready(tmp_path)
        card = day.answer(USER, "Sorry, I forgot. The whole day was crazy", NOW).actions[0].action_id.split(":")[2]
        assert "still open" in day.press(user_id=USER, row_id=card, action="why_no", now=NOW) and s.status() == [("obedience_missed", "waiting")]
        assert "closed" in day.press(user_id=USER, row_id=card, action="why_yes", now=NOW) and s.status() == [("obedience_missed", "waiting")]

    def test_nothing_open_nothing_asked(self, tmp_path) -> None:
        s = Signals(tmp_path)
        assert s.signals.get_open_question(USER) is None


class TestWhileThePcIsOff:
    """D175: the owner's open questions wait for the time the bot was off; another wearer's ran out meanwhile."""

    def test_open_questions_wait(self, tmp_path) -> None:
        from tests.system.test_chaster_wearer_e2e import E2E
        rt, calls = E2E(tmp_path).runtime, []
        rt.detectors = SimpleNamespace(signals=SimpleNamespace(extend_for_downtime=lambda **kw: calls.append(kw) or 1))
        rt.last_alive = None
        rt.move_deadlines(NOW), rt.move_deadlines(NOW + timedelta(minutes=2))
        assert calls == []                                                                  # it ran all the time
        rt.move_deadlines(NOW + timedelta(hours=9))
        assert calls == [{"down_since": NOW + timedelta(minutes=2), "back_at": NOW + timedelta(hours=9)}]
        rt.move_deadlines(NOW + timedelta(hours=9, minutes=2))
        assert len(calls) == 1

    def test_also_after_a_restart(self, tmp_path) -> None:
        import sqlite3
        from tests.system.test_chaster_wearer_e2e import E2E
        e = E2E(tmp_path)
        with sqlite3.connect(e.runtime.db_path) as conn:
            conn.execute("UPDATE system_startup_lease SET acquired_at = '2026-10-14T20:00:00Z', expires_at = NULL, held_by = NULL")
        conn.close()
        again = e.supervisor._factory.build(e.tenant_id)
        assert again.last_alive == datetime(2026, 10, 14, 20, tzinfo=timezone.utc)

    def test_a_failure_is_tried_again(self, tmp_path) -> None:
        from tests.system.test_chaster_wearer_e2e import E2E
        rt = E2E(tmp_path).runtime
        rt.detectors = SimpleNamespace(signals=SimpleNamespace(extend_for_downtime=lambda **kw: 1 / 0))
        rt.last_alive = NOW
        rt.move_deadlines(NOW + timedelta(hours=5))
        assert rt.last_alive == NOW


def test_whose_day() -> None:
    row = {"local_date": DAY.isoformat()}                                               # a Saturday
    assert [_whose_day(row, d) for d in (DAY, date(2026, 12, 6), date(2026, 12, 7))] == ["Today's", "Yesterday's", "Saturday's"] and _whose_day({}, DAY) == "Today's"


def test_a_missed_task_is_judged_up_to_its_deadline() -> None:
    row = {"created_at": "2026-12-05T08:00:00Z", "deadline": "2026-12-05T20:30:00Z"}
    later = AFTERNOON + timedelta(days=2)
    assert _span(row, "missed", later)[1] == datetime(2026, 12, 5, 20, 30, tzinfo=timezone.utc)
    assert _span(row, "rejected", later)[1] == later and _span({**row, "deadline": None}, "missed", later)[1] == later


def test_the_two_halves_of_a_check_in_fit_together() -> None:
    from supervision.checkins import with_addition
    plan = " And what are you getting done today? Give me one or two concrete things."
    assert with_addition("How's the cage today?", plan) == "How's the cage today?" + plan
    assert with_addition("And what have you got done today?", plan) == "And what have you got done today? And what's still to come? Give me one or two concrete things."
