"""D178 (owner, 2026-12-11): what other wearers can say in ordinary words works for him too, within his own rules. Invented examples; no network, no model."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from infractions.signals import SignalKind
from system.owner_everyday import REST, STOPPED, OwnerEveryday, wire_owner
from system.wearer_everyday import UNWELL
from tests.infractions.test_detectors import DOMAIN, NOW, USER
from tests.infractions.test_detectors import World as Signals
from tests.obedience.test_moved_days import Plan, insert
from tests.obedience.test_obedience import U, World
from training.how_to import how_to
from training.plan import OWNER_PLAN
from training.service import _parse_entry, entries_in_words

AFTERNOON = datetime(2026, 12, 5, 14, tzinfo=timezone.utc)
SWITCHED: list = []


def owner(w, on=("workouts", "erotic_tasks"), user=U) -> OwnerEveryday:
    SWITCHED.clear()
    day = OwnerEveryday(user_id=user, features=lambda u, text, now: SWITCHED.append(text) or f"({text})", feature_on=lambda f: f in on, local=lambda at: at)
    day.obedience = getattr(w, "tasks", None)
    return day


def card(reply) -> str:
    return reply.actions[0].action_id.split(":")[2]


class TestAWorkoutDay:
    def test_pain_is_asked_about_and_a_yes_takes_it_off(self, tmp_path) -> None:
        w = World(tmp_path)
        insert(w)
        day = owner(w)
        asked = day.answer(U, "My knee hurts, can I skip the workout?", AFTERNOON)
        assert asked.text == REST and w.row()["status"] == "assigned"
        assert "Take it easy" in day.press(user_id=U, row_id=card(asked), action="rest_no", now=AFTERNOON) and w.row()["status"] == "assigned"
        assert "closed" in day.press(user_id=U, row_id=card(asked), action="rest_yes", now=AFTERNOON)
        asked = day.answer(U, "My knee hurts, can I skip the workout?", AFTERNOON)
        assert day.press(user_id=U, row_id=card(asked), action="rest_yes", now=AFTERNOON) == UNWELL
        assert (w.row()["status"], w.row()["outcome"]) == ("cancelled", "health_or_safety")

    def test_only_the_workout_comes_off(self, tmp_path) -> None:
        w = World(tmp_path)
        insert(w)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) VALUES ('t2', ?, '2026-12-05', 'x', 'X.', ?, 'planned', ?, 1)",
                         (U, AFTERNOON.isoformat(), AFTERNOON.isoformat()))
            conn.commit()
        assert w.tasks.can_rest(AFTERNOON) and w.tasks.rest_today(AFTERNOON) and not w.tasks.can_rest(AFTERNOON)
        with w.core.transaction() as tx:
            assert {r["id"]: r["status"] for r in tx.fetch_all("SELECT id, status FROM obedience_tasks")} == {"t1": "cancelled", "t2": "planned"}

    def test_no_workout_no_question(self, tmp_path) -> None:
        w = World(tmp_path)
        assert owner(w).answer(U, "My knee hurts", AFTERNOON) is None and not w.tasks.can_rest(AFTERNOON)

    def test_no_time_offers_to_move_it_without_a_wrong_length(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan()
        w.tasks.training.log_in_words = lambda user_id, text, now: None
        insert(w)
        offer = owner(w).answer(U, "I don't have time for the workout today", AFTERNOON)
        assert offer.text.startswith("You have until 20:30. If today really leaves no room") and "half an hour" not in offer.text and offer.actions[0].label == "Move it"


class TestTraining:
    def test_his_sets_in_a_sentence(self, tmp_path) -> None:
        from training.service import TrainingPlan
        w = World(tmp_path)
        w.tasks.training = TrainingPlan(w.core, user_id=U, free_time=lambda at: True, today=lambda at: at.date())
        insert(w)
        said = owner(w).answer(U, "Done. Squats 105 kg 9, 9, 8, 8 and pull-ups 8, 7, 6", AFTERNOON)
        assert "Back squat" in said and "Pull-ups" in said and w.row()["status"] == "assigned"         # the photo in Chaster is still what counts
        with w.core.transaction() as tx:
            logged = {r["exercise"]: (r["weight"], r["reps"]) for r in tx.fetch_all("SELECT exercise, weight, reps FROM training_logs")}
        assert logged["squat"] == (105.0, "9,9,8,8") and logged["pullups"][1] == "8,7,6"

    @pytest.mark.parametrize("text, entries", [
        ("I did 3x8 bench press at 77.5 kg and lateral raises 14 15,12", [("bench", [(77.5, [8, 8, 8])]), ("lateral", [(14.0, [15, 12])])]),
        ("Pull-ups +15 kg 7,6,5 and curls 14 kg 12, 10", [("pullups", [(15.0, [7, 6, 5])]), ("curl", [(14.0, [12, 10])])]),
        ("3 sets of 10 hip thrusts with 110 kg", [("hip_thrust", [(110.0, [10, 10, 10])])]),
        ("bench 75 kg 3 sets of 8, then cable rows 38 kg 12,12,11", [("bench", [(75.0, [8, 8, 8])]), ("cable_row", [(38.0, [12, 12, 11])])])])
    def test_the_weight_is_never_lost(self, text, entries) -> None:
        assert [(p[0], p[2]) for p in (_parse_entry(OWNER_PLAN, e) for e in entries_in_words(OWNER_PLAN, text))] == entries

    def test_how_his_exercises_are_done(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = SimpleNamespace(plan=OWNER_PLAN, log_in_words=lambda *a: None)
        day = owner(w)
        assert day.answer(U, "How do I do a hip thrust?", AFTERNOON).startswith("Hip thrust, 1 s hold at the top: Upper back against the bench")
        assert day.answer(U, "How many hip thrusts did I do?", AFTERNOON) is None

    def test_every_exercise_of_his_plan_has_its_own_instructions(self) -> None:
        texts = {key: how_to(e.name) for key, e in OWNER_PLAN.exercises.items()}
        assert all(texts.values()) and len(set(texts.values())) == len(texts)
        assert "bar" in texts["squat"] and "shoulders" in texts["front_squat"] and "30 degrees" in texts["incline"] and "handle to your belly" in texts["cable_row"]
        assert "bar on your back" in texts["calf"] and "long stride" in texts["bulgarian"] and "Hook your feet" in texts["crunch"]


class TestOrdinaryWords:
    def test_a_switch_goes_through_his_own_command(self, tmp_path) -> None:
        day = owner(World(tmp_path))
        assert day.answer(U, "Turn the workouts off please", AFTERNOON) == "(workouts off)" and SWITCHED == ["workouts off"]         # the 24 hours of `workouts off` stay

    def test_a_task(self, tmp_path) -> None:
        w = World(tmp_path)
        day = owner(w)
        w.tasks.task_now = lambda now: "You've had today's task."
        w.tasks.extra_task_command = lambda u, text, now: f"<{text}>"
        assert day.answer(U, "Can I have a task, please?", AFTERNOON) == "<extra task>"
        w.tasks.task_now = lambda now: "Today's task is already out."
        assert day.answer(U, "Can I have a task, please?", AFTERNOON) == "Today's task is already out."
        assert owner(w, on=()).answer(U, "Can I have a task, please?", AFTERNOON) is None

    def test_the_safeword_stops_the_toy_and_the_task(self, tmp_path) -> None:
        w, stopped = World(tmp_path), []
        insert(w)
        w.tasks.toy = SimpleNamespace(stop=lambda: stopped.append(1))
        assert owner(w).stop_word(U, "red", AFTERNOON).startswith(STOPPED) and stopped == [1] and w.row()["outcome"] == "health_or_safety"
        assert owner(w).stop_word(U, "I painted it red", AFTERNOON) is None
        w.tasks.toy = SimpleNamespace(stop=lambda: 1 / 0)
        assert owner(w).stop_word(U, "red", AFTERNOON).startswith(STOPPED)

    def test_purple_onion_is_his_safeword_and_holds_claude(self, tmp_path) -> None:
        """D223: "purple onion(s)" stops everything as "red" does and puts Claude's control on hold."""
        from system.owner_everyday import CLAUDE_HOLD, purple_onion
        w, stopped = World(tmp_path), []
        insert(w)
        w.tasks.toy = SimpleNamespace(stop=lambda: stopped.append(1))
        reply = owner(w).stop_word(U, "Purple onions!", AFTERNOON)
        assert reply.startswith(STOPPED) and CLAUDE_HOLD in reply and stopped == [1] and w.row()["outcome"] == "health_or_safety"
        assert purple_onion("purple onion") and purple_onion("PURPLE ONION.") and purple_onion("purple-onions purple onions")
        assert not purple_onion("I bought a purple onion at the market today for the salad we are making tonight with my family and friends")
        assert not purple_onion("a red onion") and owner(w).stop_word(U, "onions", AFTERNOON) is None

    def test_the_hours_he_is_alone_are_never_taken_from_a_sentence(self, tmp_path) -> None:
        day = owner(World(tmp_path))
        assert day.answer(U, "I'm home alone until 8", AFTERNOON) is None and day.notice(U, "I'm home alone until 8", AFTERNOON) is None

    @pytest.mark.parametrize("text", ["Good morning", "I had a great day at the lake", "What do you think about music?", "Legs are my favourite day"])
    def test_talk_stays_talk(self, tmp_path, text) -> None:
        w = World(tmp_path)
        insert(w)
        w.tasks.training = SimpleNamespace(plan=OWNER_PLAN, log_in_words=lambda *a: None)
        assert owner(w).answer(U, text, AFTERNOON) is None


class TestAReason:
    def test_a_typed_yes_hands_it_in(self, tmp_path) -> None:
        s = Signals(tmp_path)
        s.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s1", trust_domain=DOMAIN, now=NOW, detail="Today's workout failed.", wearer_text="What happened?",
                               window=(NOW - timedelta(hours=1), NOW))
        day = owner(SimpleNamespace(), user=USER)
        day.signals = s.signals
        assert "Is that your answer to this?" in day.answer(USER, "Sorry, I fell asleep after school", NOW).text
        day.answer(USER, "yes", NOW)
        assert s.q("SELECT explanation FROM infraction_signals")[0]["explanation"] == "Sorry, I fell asleep after school"
        assert day.answer(USER, "yes", NOW) is None                                      # an ordinary yes again

    def test_other_talk_closes_the_question(self, tmp_path) -> None:
        s = Signals(tmp_path)
        s.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s1", trust_domain=DOMAIN, now=NOW, detail="Today's workout failed.", wearer_text="What happened?",
                               window=(NOW - timedelta(hours=1), NOW))
        day = owner(SimpleNamespace(), user=USER)
        day.signals = s.signals
        day.answer(USER, "Sorry, I fell asleep after school", NOW), day.answer(USER, "Nice weather today", NOW)
        assert day.answer(USER, "yes", NOW) is None and s.status() == [("obedience_missed", "waiting")]


def test_it_is_wired_for_him() -> None:
    service = SimpleNamespace(features_command=lambda *a: None)
    obedience = SimpleNamespace(user_id=U)
    day = wire_owner(service, obedience, features=SimpleNamespace(is_on=lambda u, f: True), gear=None, exemptions=None, signals=None, seal="seal", meaning=None, local=lambda at: at)
    assert service.everyday == day.answer and service.stop_word == day.stop_word and service.noticed == day.notice and service.seal_check == "seal"
    source = (Path(__file__).parents[2] / "bot" / "discord_bot.py").read_text(encoding="utf-8")
    assert "owner_day = wire_owner(" in source and 'bot.dm_actions["wearer"] = ObedienceDm(owner_day' in source
