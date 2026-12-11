"""D172 (2026-12-10): a training plan for another wearer in pounds, minutes and bands, approved with one answer, given in the morning, and reported in ordinary words. Invented examples."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from custom_tasks.service import CustomTasks
from custom_tasks.training_interview import DECLINED, TrainingInterview, get_training_answers
from system.wearer_everyday import Everyday
from system.wearer_requests import about_the_plan, says_session_done
from tests.obedience.test_obedience import MORNING, U, World
from training.how_to import asks_how, how_to, says_unfamiliar
from training.plan import OWNER_PLAN, plan_from_json, plan_summary
from training.service import TrainingPlan, _parse_entry, entries_in_words


def ex(key, name, unit, low, high, start=0.0, step=0.0, sets=3, rest="60 s", aliases=()):
    return {"key": key, "name": name, "sets": sets, "low": low, "high": high, "start": start, "step": step, "unit": unit, "rest": rest, "aliases": list(aliases)}


DATA = {
    "exercises": [ex("goblet", "Goblet squat", "lb", 8, 12, 15), ex("one_arm_row", "One-arm row", "lb/hand", 8, 12, 15, 5, aliases=["rows", "row"]), ex("pushup", "Push-up", "bw", 5, 12, 0, 5, aliases=["pushups", "push ups"]),
                  ex("pull_apart", "Band pull-apart", "band", 12, 20), ex("walk", "Treadmill, brisk walk", "min", 15, 25, sets=1, rest="-", aliases=["treadmill", "walk"])],
    "sessions": {"legs_a": {"title": "Legs A", "exercises": ["goblet", "walk"]}, "legs_a_short": {"title": "Legs A, short", "exercises": ["goblet"]},
                 "legs_b": {"title": "Legs B", "exercises": ["goblet", "walk"]}, "legs_b_short": {"title": "Legs B, short", "exercises": ["walk"]},
                 "upper": {"title": "Upper body", "exercises": ["one_arm_row", "pushup", "pull_apart"]}, "upper_short": {"title": "Upper body, short", "exercises": ["pushup"]}},
    "schedule": {"legs": "saturday", "upper": "tuesday", "short": ["thursday"]}}
PLAN = plan_from_json(DATA)


def test_the_plan_reads_naturally_and_asks_for_no_photo() -> None:
    text = plan_summary(PLAN, photos=False)
    assert "- Goblet squat: 3 x 8-12, start 15 lb, rest 60 s" in text and "- One-arm row: 3 x 8-12, start 15 lb per hand" in text
    assert "- Treadmill, brisk walk: 15-25 min" in text and "- Band pull-apart: 3 x 12-20, with a band" in text and "Push-up: 3 x 5-12, body weight" in text
    assert "no photo" in text and "Photo" not in text and "mandatory" not in text
    assert "Photo of the gym only." in plan_summary(PLAN) and PLAN.mass == "lb" and OWNER_PLAN.mass == "kg"


@pytest.mark.parametrize("text, entries", [
    ("Done. Goblet squats 15 lb 12, 10, 10 and push-ups 3 sets of 9", [("goblet", [(15.0, [12, 10, 10])]), ("pushup", [(None, [9, 9, 9])])]),
    ("I did rows 3x10 at 20 lbs, then the treadmill for 20 minutes", [("one_arm_row", [(20.0, [10, 10, 10])]), ("walk", [(None, [20])])]),
    ("All done Sir! goblet squat 12,12,12; band pull-apart 15 15 15", [("goblet", [(None, [12, 12, 12])]), ("pull_apart", [(None, [15, 15, 15])])]),
    ("push-ups: 10, 9, 8\nrow 3 sets of 10 reps with 15 pounds", [("pushup", [(None, [10, 9, 8])]), ("one_arm_row", [(15.0, [10, 10, 10])])]),
    ("Done Sir: 20 minutes on the treadmill and 3 sets of 10 push-ups", [("walk", [(None, [20])]), ("pushup", [(None, [10, 10, 10])])]),
    ("3 sets of 10 one-arm rows, goblet squat 12, 10, 9 and 3x8 push-ups on the bench", [("one_arm_row", [(None, [10, 10, 10])]), ("goblet", [(None, [12, 10, 9])]),
                                                                                       ("pushup", [(None, [8, 8, 8])])]),
    ("I walked the dog for 20 minutes", []), ("Goblet squats felt heavy today", []), ("Can I do push-ups tomorrow?", []), ("", [])])
def test_sets_in_ordinary_words(text, entries) -> None:
    assert [(p[0], p[2]) for p in (_parse_entry(PLAN, e) for e in entries_in_words(PLAN, text))] == entries


def test_the_session_is_over_or_not() -> None:
    assert all(says_session_done(t) for t in ("Done. Push-ups 10, 9, 8", "Finished, Sir: rows 10,10,10", "I did my workout: push-ups 10, 10"))
    assert not any(says_session_done(t) for t in ("Push-ups 10, 9, 8", "Not done yet, push-ups 10, 9", "almost done, rows 10"))


@pytest.mark.parametrize("text, said", [("Start with it", "plan_yes"), ("The plan looks great, Sir", "plan_yes"), ("I love the plan", "plan_yes"), ("The plan looks good but can we skip Saturdays?", "plan_change"),
                                        ("I don't want a training plan", "plan_no"), ("I have a plan for tonight", None), ("That looks good", None), ("Let's start the plan", "plan_yes")])
def test_what_they_say_about_the_plan(text, said) -> None:
    assert about_the_plan(text) == said


class Wearer:
    def __init__(self, tmp_path) -> None:
        self.w = World(tmp_path)
        self.custom = CustomTasks(self.w.core, user_id=U)
        self.custom.photos = lambda: False
        self.told, self.on = [], set()
        self.day = Everyday(user_id=U, features=lambda *a: None, feature_on=lambda f: f in self.on, own=None, schedule=None,
                            alone=SimpleNamespace(hours=SimpleNamespace(settled=lambda d: False)), local=lambda at: at)
        self.day.custom, self.day.photos, self.day.start_workouts = self.custom, lambda: False, lambda at: self.on.add("workouts")
        self.day.interview = TrainingInterview(self.w.core, user_id=U, gym=lambda: [], wanted=lambda: False, has_plan=self.custom.has_plan, tell_keyholder=lambda k, t: self.told.append(t))

    def ask(self, text, at=MORNING):
        said = self.day.answer(U, text, at)
        return getattr(said, "text", said)


class TestTheAnswerToThePlan:
    def test_the_notice_is_the_plan_with_three_answers(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        with x.w.core.transaction() as tx:
            [row] = tx.fetch_all("SELECT text, actions_json FROM notifications WHERE dedupe_key = 'custom_tasks:plan:1'")
        assert "Goblet squat: 3 x 8-12" in row["text"] and "Nothing starts before you say yes" in row["text"] and "`" not in row["text"]
        assert all(label in row["actions_json"] for label in ("Yes, start with it", "Change something", "No plan for me"))

    def test_the_photo_switch_is_read_from_the_same_database(self, tmp_path) -> None:
        """Live, 2026-12-10: the CLI reads the switch with its own transaction, so it must not happen while the plan is being saved."""
        from obedience.service import set_task_photos, task_photos_on
        x = Wearer(tmp_path)
        set_task_photos(x.w.core, U, False, MORNING)
        x.custom.photos = lambda: task_photos_on(x.w.core, U)
        assert x.custom.propose_plan(DATA, MORNING) == 1 and "no photo" in x.custom.command(U, "training plan", MORNING)

    def test_yes_starts_the_workouts(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        assert x.day.press(user_id=U, row_id="7", action="plan_yes", now=MORNING).startswith("That plan isn't waiting") and x.on == set()
        assert "It's your plan now" in x.day.press(user_id=U, row_id="1", action="plan_yes", now=MORNING)
        assert x.on == {"workouts"} and x.custom.training_plan() is not None and x.custom.waiting_plan() is None

    def test_yes_in_their_own_words(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        assert x.ask("The plan looks great") is None                                # nothing waits: an ordinary message
        x.custom.propose_plan(DATA, MORNING)
        assert "It's your plan now" in x.ask("The plan looks great, Sir")

    def test_a_change_is_kept_for_who_writes_it(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        assert "what should be different" in x.day.press(user_id=U, row_id="1", action="plan_change", now=MORNING)
        assert x.ask("Please less rowing and more walking").startswith("Noted. I have it changed")
        assert "Wants changed: Please less rowing" in get_training_answers(x.w.core, U)["answers"] and "want something changed" in x.told[0] and x.on == set()
        assert x.ask("Thank you Sir") is None                                       # only their next words

    def test_a_change_they_already_spelled_out_is_not_asked_again(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        assert x.ask("The plan looks good but can we skip Saturdays?").startswith("Noted. I have it changed")
        assert "Wants changed: The plan looks good but can we skip Saturdays?" in get_training_answers(x.w.core, U)["answers"]
        x.custom.propose_plan(DATA, MORNING)
        assert x.ask("Can we change something in the plan?").startswith("Tell me what should be different")

    def test_no_is_a_no(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        assert x.day.press(user_id=U, row_id="1", action="plan_no", now=MORNING) == DECLINED and not x.custom.has_plan()


class TestASession:
    def ready(self, tmp_path):
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        x.custom.decide_plan(True, MORNING)
        x.on.add("workouts")
        training = TrainingPlan(x.w.core, user_id=U, free_time=lambda at: True, today=lambda at: at.date(), plan=x.custom.training_plan)
        return x, training

    def test_the_day_shows_it_without_a_command(self, tmp_path) -> None:
        x, training = self.ready(tmp_path)
        day = MORNING.date() + timedelta(days=(1 - MORNING.weekday()) % 7)                        # Tuesday: upper body
        details = training.day_task(day).details
        assert "One-arm row: 3 x 8-12, 15 lb per hand, rest 60 s" in details and "\"Done. One-arm row 15 lb 8, 8, 8\"" in details and "`log" not in details

    def test_done_with_the_sets(self, tmp_path) -> None:
        x, training = self.ready(tmp_path)
        pressed, out = [], {"id": "t1", "catalog_key": "training:upper"}
        x.day.obedience = SimpleNamespace(training=training, open_task=lambda: out, press=lambda **kw: pressed.append(kw["action"]) or "Good. Your task counts as done.", has_task_now=lambda: True)
        said = x.ask("Rows 12, 12, 12")
        assert "next time 20 lb per hand" in said and said.endswith("Tell me when the whole session is done.") and pressed == []
        said = x.ask("Done. Push-ups 10, 9, 8 and band pull-apart 20, 20, 20")
        assert said.startswith("Good. Your task counts as done.") and "a stronger band" in said and pressed == ["done"]
        assert training.weight("one_arm_row") == 20.0

    def test_no_heavier_weight_at_home(self, tmp_path) -> None:
        _x, training = self.ready(tmp_path)
        assert "Stay with it until every set reaches 20" in training.log_in_words(U, "band pull-apart 12, 12, 12", MORNING)
        assert "make it harder next time" in training.log_in_words(U, "goblet squats 12, 12, 12", MORNING)
        assert "faster or steeper" in training.log_in_words(U, "treadmill 25 minutes", MORNING) and training.log_in_words(U, "Good morning", MORNING) is None


class TestHowItIsDone:
    """D173 (2026-12-11): a wearer who meets an exercise for the first time is told how it is done."""

    def test_every_exercise_here_has_instructions_that_fit(self) -> None:
        assert "against your chest" in how_to("Goblet squat") and "opposite leg" in how_to("Dead bug") and "Push with your legs" in how_to("Rowing machine") == how_to("Steady rowing")
        assert "bench" in how_to("One-arm row") and "edge of the bench" in how_to("Push-up on the bench") and "wider than your shoulders" in how_to("Push-up")
        assert "light band" in how_to("Band rotation outwards") and how_to("Underwater basket weaving") is None and how_to("Brisk walk") is None and how_to("Arrow") is None

    @pytest.mark.parametrize("text, asks", [("How do I do a goblet squat?", True), ("What is a band pull-apart, Sir?", True), ("Can you explain the one-arm row", True), ("How many push-ups today?", False),
                                            ("How heavy should the goblet squat be", False), ("Goblet squats 12, 12, 12", False)])
    def test_the_question(self, text, asks) -> None:
        assert asks_how(text) is asks

    def test_something_new(self) -> None:
        assert all(says_unfamiliar(t) for t in ("I've never done these exercises", "Some of them are new to me", "I don't know what these are"))
        assert not any(says_unfamiliar(t) for t in ("I did all of these", "Exercise is nothing new", "My new cage is here"))

    def test_asking_before_and_after_the_yes(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        assert x.ask("How do I do a goblet squat?") is None                          # no plan: the model's
        x.custom.propose_plan(DATA, MORNING)
        assert x.ask("How do I do a goblet squat?").startswith("Goblet squat: Hold one weight")
        assert "How do I do the goblet squat?" in x.ask("The plan looks great, Sir")
        x.day.start_workouts(MORNING)
        assert x.ask("Two of the exercises are new to me, Miss").startswith("That's no problem. The first time")
        said = x.ask("How do I do the rows and the push-ups?")
        assert "One-arm row: Put one hand" in said and "Push-up: Hands" in said and "Goblet" not in said and x.ask("How do I look today?") is None

    def test_only_the_first_session_explains(self, tmp_path) -> None:
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        x.custom.decide_plan(True, MORNING)
        training = TrainingPlan(x.w.core, user_id=U, free_time=lambda at: True, today=lambda at: at.date(), plan=x.custom.training_plan)
        day = MORNING.date() + timedelta(days=(1 - MORNING.weekday()) % 7)                        # Tuesday: upper body
        first = training.day_task(day).details
        assert "How it's done:\n- One-arm row: Put one hand" in first and first == training.day_task(day).details
        assert "How it's done" not in training.day_task(day + timedelta(days=7)).details


class TestALostAnswer:
    """Live, 2026-12-11: the "1" for "Yes, start with it" was recorded, then refused."""

    def ready(self, tmp_path, choice, at):
        x = Wearer(tmp_path)
        x.custom.propose_plan(DATA, MORNING)
        x.day.last_choice = lambda prefix: (choice, at) if choice.startswith(prefix) else None
        return x

    def notices(self, x):
        with x.w.core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'custom_tasks:plan:%:answer'")]

    def test_it_is_carried_out_and_told_once(self, tmp_path) -> None:
        x = self.ready(tmp_path, "wearer:plan_yes:1", MORNING)
        x.day.finish_plan_answer(MORNING + timedelta(minutes=1))
        assert x.on == set()                                                         # still on its way
        for _ in range(2):
            x.day.finish_plan_answer(MORNING + timedelta(hours=7))
        assert x.on == {"workouts"} and x.custom.waiting_plan() is None
        [said] = self.notices(x)
        assert said.startswith("Your answer to the training plan got stuck on my side.") and "It's your plan now" in said

    def test_an_answer_to_an_older_plan_decides_nothing(self, tmp_path) -> None:
        x = self.ready(tmp_path, "wearer:plan_yes:1", MORNING)
        x.custom.propose_plan(DATA, MORNING)                                         # plan 2 waits now
        x.day.finish_plan_answer(MORNING + timedelta(hours=7))
        assert x.on == set() and x.custom.waiting_plan() == 2 and self.notices(x) == []

    def test_the_last_choice_is_read_from_the_record(self, tmp_path) -> None:
        from application.models import ActionSpec
        from messaging.typed_actions import TypedActions, get_last_choice
        w = World(tmp_path)
        typed = TypedActions(w.core)
        assert get_last_choice(w.core, U, "wearer:plan_") is None
        typed.offer(U, "Choose", (ActionSpec(action_id="wearer:plan_yes:1", label="Yes"),), MORNING)
        assert typed.match(U, "1", MORNING) == "wearer:plan_yes:1"
        assert get_last_choice(w.core, U, "wearer:plan_") == ("wearer:plan_yes:1", MORNING) and get_last_choice(w.core, "someone", "wearer:plan_") is None
