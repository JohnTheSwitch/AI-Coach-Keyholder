"""D170 (owner, 2026-12-10: "ask him for his equipment and then do a training plan from it"): the questions before another wearer's training plan. Invented examples, no network, no model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_tasks.training_interview import DECLINED, OPEN_FOR, TrainingInterview, get_training_answers, topics_in
from database.database import Database
from infrastructure.database import Database as Core
from tests.system.test_chaster_wearer_e2e import E2E

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
U = "wearer"
ALL = ("A foldable bench and two 15 lb dumbbells. Mondays and Fridays, 40 minutes. I currently walk a lot. I'd like to get stronger. No injuries.")


class World:
    def __init__(self, tmp_path, meaning=lambda text: "ANSWER") -> None:
        Database(tmp_path / "t.db").migrate(now=NOW)
        self.core, self.told = Core(tmp_path / "t.db"), []
        self.gym, self.wanted, self.plan = ["treadmill", "free weights"], True, False
        self.i = TrainingInterview(self.core, user_id=U, gym=lambda: self.gym, wanted=lambda: self.wanted, has_plan=lambda: self.plan, meaning=meaning,
                                   tell_keyholder=lambda key, text: self.told.append((key, text)))

    def notices(self):
        with self.core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'training:interview'")]


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_the_topics_of_a_message() -> None:
    assert topics_in(ALL) == ["equipment", "time", "now", "goal", "body"]
    assert topics_in("Thank you Sir") == [] and topics_in("My knee hurts") == ["body"]


class TestAsking:
    def test_once_and_with_what_is_known(self, w) -> None:
        assert w.i.ask_tick(NOW) and not w.i.ask_tick(NOW + timedelta(days=3))
        [text] = w.notices()
        assert "So far I know: treadmill, free weights." in text and "how heavy are your weights" in text and "doctor told you to avoid" in text

    @pytest.mark.parametrize("why", ["no gym", "does not like it", "has a plan"])
    def test_not_by_itself(self, w, why) -> None:
        w.gym, w.wanted, w.plan = [] if why == "no gym" else w.gym, why != "does not like it", why == "has a plan"
        assert not w.i.ask_tick(NOW) and w.notices() == []

    def test_whoever_asks_for_workouts_gets_the_questions(self, w) -> None:
        w.gym, w.wanted = [], False
        assert "What do you have at home" in w.i.start(NOW) and "What do you have at home" in w.i.start(NOW)
        w.i.answer(U, ALL, NOW)
        assert "is being written" in w.i.start(NOW)
        w.plan = True
        assert w.i.start(NOW) is None


class TestAnswering:
    def test_all_at_once(self, w) -> None:
        w.i.ask_tick(NOW)
        assert w.i.answer(U, ALL, NOW).startswith("That's everything I need.")
        assert get_training_answers(w.core, U)["answers"] == ALL
        assert w.told == [("training:answers:all", "They answered the questions for their training plan. Claude can read the answers and write the plan.")]

    def test_bit_by_bit(self, w) -> None:
        w.i.ask_tick(NOW)
        said = w.i.answer(U, "I also have a bench, Sir", NOW)
        assert said.startswith("Noted") and "which days suit you" in said and "equipment" not in said and "not all of them yet" in w.told[0][1]
        assert w.i.answer(U, "Tuesdays, half an hour", NOW) == "Noted, thank you."
        assert "what exercise you do now" in w.i.answer(U, "I want more stamina", NOW) and len(w.told) == 1
        assert w.i.answer(U, "I used to row for years. My back is fine", NOW).startswith("That's everything") and len(w.told) == 2
        assert w.i.answer(U, "The bench folds, by the way", NOW) == "Noted, I've added it."
        assert get_training_answers(w.core, U)["answers"].count("\n") == 4

    def test_what_is_no_answer(self, w) -> None:
        assert w.i.answer(U, ALL, NOW) is None                                                  # never asked
        w.i.ask_tick(NOW)
        assert w.i.answer(U, "Good morning Sir", NOW) is None and w.i.answer("someone", ALL, NOW) is None
        assert w.i.answer(U, "My shoulder hurts", NOW) is None                                  # a health message is handled as one
        assert w.i.answer(U, ALL, NOW + OPEN_FOR + timedelta(minutes=1)) is None
        w.i._meaning = lambda text: "OTHER"
        assert w.i.answer(U, "I have a meeting on Monday", NOW) is None and w.told == []

    def test_without_a_model_two_topics_count(self, w) -> None:
        for broken in (None, lambda text: 1 / 0):
            w.i._meaning = broken
            w.i.start(NOW)
            assert w.i.answer(U, "On Monday", NOW) is None and w.i.answer(U, "Can I train on Monday with the bench?", NOW) is None
            assert w.i.answer(U, "A bench, and Mondays are best", NOW) is not None

    @pytest.mark.parametrize("text", ["No training plan please", "I don't want workouts, Sir", "I don't want a training plan."])
    def test_a_no_ends_it(self, w, text) -> None:
        w.i.ask_tick(NOW)
        assert w.i.answer(U, text, NOW) == DECLINED and w.i.answer(U, ALL, NOW) is None and not w.i.ask_tick(NOW)
        assert "equipment" in w.i.start(NOW) and w.i.answer(U, ALL, NOW) is not None              # they changed their mind


def test_the_whole_way_over_chaster(tmp_path) -> None:
    e = E2E(tmp_path)
    e.say("hello")
    for _ in range(12):
        if e.runtime.application_service.onboarding_service.is_complete(e.runtime.application_service.onboarding_service.get_or_create_preferences(e.runtime.wearer_user_id, now=NOW)[0]):
            break
        e.say("1")
    e.runtime.everyday.interview = TrainingInterview(e.runtime.core, user_id=e.runtime.wearer_user_id, gym=lambda: [], wanted=lambda: True, has_plan=lambda: False)
    assert e.runtime.everyday.custom is e.runtime.custom_tasks and e.runtime.everyday.start_workouts is not None     # D172: the plan's answers, for everybody
    assert "I want you on a training plan" in e.say("workouts on") and not e.runtime.features.is_on(e.runtime.wearer_user_id, "workouts")
    assert "That's everything I need" in e.say(ALL)
    assert e.runtime.everyday.press(user_id=e.runtime.wearer_user_id, row_id="interview", action="training_no", now=NOW) == DECLINED
