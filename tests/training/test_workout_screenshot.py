"""D199 (owner, 2026-12-13): a screenshot of a finished workout in his app counts for that day's training session like the Chaster photo of the gym.
Every reading here is invented. No network, no model."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

from obedience.service import SCREENSHOT, SCREENSHOT_LINE, get_verified_training
from tests.obedience.test_obedience import MORNING, U, TestTrainingAndExemptions, World
from training.screenshot import WorkoutScreenshot, workout_date

TODAY = MORNING.date()
GOOD = {"is_workout": True, "relative_day": "today", "day": None, "month": None, "weekday": None, "duration_minutes": 68,
        "blocks": [{"name": "Bench Press (Barbell)", "sets": ["80 kg \u00d7 5"]}, {"name": "Pull Up (Weighted)", "sets": ["10 kg \u00d7 8"]},
                   {"name": "Incline Bench Press (Dumbbell)", "sets": ["44 kg \u00d7 9"]}, {"name": "Seated Cable Row", "sets": ["40 kg \u00d7 11"]}]}


def _reader(**changes):
    return lambda image: json.dumps(GOOD | changes)


def _screens(w, read=None, now=MORNING):
    return WorkoutScreenshot(w.core, user_id=U, read=read or _reader(), today=lambda at: at.date(), settle=w.tasks.screenshot_proof,
                             sessions=w.tasks.training_dates)


def _session(w, status="assigned", outcome=None):
    TestTrainingAndExemptions()._training_row(w, status=status, outcome=outcome)


class TestTheDate:
    @pytest.mark.parametrize("reading, expected", [
        ({"relative_day": "Today"}, TODAY), ({"relative_day": "yesterday"}, TODAY - timedelta(days=1)),
        ({"day": TODAY.day, "month": TODAY.month}, TODAY), ({"day": 31, "month": 12}, date(TODAY.year - 1, 12, 31)),
        ({"weekday": TODAY.strftime("%A")}, TODAY), ({"weekday": (TODAY - timedelta(days=1)).strftime("%A")}, TODAY - timedelta(days=1)),
        ({}, None), ({"day": 31, "month": 2}, None), ({"day": 3, "month": None}, None),
        ({"relative_day": "yesterday", "day": TODAY.day, "month": TODAY.month}, TODAY)])          # live: the model added a "yesterday" the screen didn't show
    def test_read_from_the_screen(self, reading, expected) -> None:
        assert workout_date(reading, TODAY) == expected


class TestASessionOutInChaster:
    def test_it_passes_and_is_taken_back_in_chaster(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        w.chaster.current = {"id": "task-t"}
        said = _screens(w).handle(U, (b"png-1",), MORNING + timedelta(hours=3))
        said = getattr(said, "text", said)
        assert said.startswith("Got it: your workout today (68 min, 4 exercises).") and "counts as verified" in said
        assert w.row()["status"] == "passed" and w.row()["outcome"] == "verified" and w.row()["review_status"] == SCREENSHOT
        assert w.chaster.unassigned == 1 and get_verified_training(w.core, U, TODAY.isoformat()) == ["training:upper"]

    def test_the_same_picture_never_counts_twice(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        screens = _screens(w)
        assert "counts as verified" in screens.handle(U, (b"png-1",), MORNING + timedelta(hours=1))
        assert screens.handle(U, (b"png-1",), MORNING + timedelta(hours=2)) == "I've already had that screenshot."

    def test_after_the_deadline_it_comes_too_late(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        said = _screens(w).handle(U, (b"png-1",), MORNING + timedelta(hours=9))
        assert "too late" in said and w.row()["status"] == "assigned"


class TestASessionTakenOffThatDay:
    @pytest.mark.parametrize("status, outcome", [("cancelled", "exemption"), ("cancelled", "plans"), ("skipped", "no_free_slot")])
    def test_it_is_credited(self, tmp_path, status, outcome) -> None:
        w = World(tmp_path)
        _session(w, status, outcome)
        said = _screens(w).handle(U, (b"png-1",), MORNING + timedelta(hours=10))
        assert "counts as verified after all" in said and get_verified_training(w.core, U, TODAY.isoformat()) == ["training:upper"]

    def test_a_missed_one_stays_missed(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w, "failed", "missed")
        said = _screens(w).handle(U, (b"png-1",), MORNING + timedelta(hours=10))
        assert "doesn't change it" in said and w.row()["status"] == "failed"


class TestWhatIsNotCounted:
    def test_no_session_means_no_reading_at_all(self, tmp_path) -> None:
        w = World(tmp_path)
        def never(image):
            raise AssertionError("read without a session")
        assert _screens(w, read=never).handle(U, (b"png-1",), MORNING) is None

    @pytest.mark.parametrize("changes, answer", [
        ({"is_workout": False}, None),
        ({"relative_day": None}, "not its date"),
        ({"relative_day": None, "day": 1, "month": 1}, "Only today's or yesterday's counts"),
        ({"blocks": [{"name": "Bench Press", "sets": ["80 kg \u00d7 5"]}], "duration_minutes": 5}, "can't see enough"),
    ])
    def test_these_readings(self, tmp_path, changes, answer) -> None:
        w = World(tmp_path)
        _session(w)
        said = _screens(w, read=_reader(**changes)).handle(U, (b"png-1",), MORNING + timedelta(hours=1))
        assert (said is None) if answer is None else (answer in said)
        assert w.row()["status"] == "assigned"

    def test_a_reading_that_fails_says_so(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        def broken(image):
            raise RuntimeError("no model")
        assert "couldn't read" in _screens(w, read=broken).handle(U, (b"png-1",), MORNING)

    def test_someone_else_is_never_read(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        assert _screens(w).handle("someone-else", (b"png-1",), MORNING) is None


def test_the_task_message_names_the_screenshot_only_when_it_counts(tmp_path) -> None:
    import dataclasses
    from types import SimpleNamespace
    w = World(tmp_path)
    session = SimpleNamespace(key="training:upper", text="Workout done: Upper body. Photo of the gym only.", details="**Upper body**")
    w.tasks._ports = dataclasses.replace(w.tasks._ports, training=lambda day: session)
    w.tasks.screenshots = True
    w.tasks.tick(MORNING)
    w.tasks.tick(w.due() + timedelta(minutes=1))
    with w.core.transaction() as tx:
        texts = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications")]
    assert any(SCREENSHOT_LINE in t for t in texts if "Today's training" in t)


# ------------------------------------------------------------------ D200: the sets, after his yes

from bot.action_buttons import DM_ACTION_TEMPLATE
from training.plan import OWNER_PLAN
from training.screenshot import exercise_key, log_lines, merged_blocks

FIRST = [("Workout title", []), ("Bench Press \u00b7 Barbell", ["60 kg \u00d7 10"]), ("Bench Press \u00b7 Barbell", ["80 kg \u00d7 5", "80 kg \u00d7 5", "75 kg \u00d7 6"]),
         ("Pull Up \u00b7 Plate", ["10 kg \u00d7 8", "10 kg \u00d7 7"]), ("Incline Bench Press \u00b7 Dumbbell", [])]
SECOND = [("Incline Bench Press \u00b7 Dumbbell", ["44 kg \u00d7 9", "44 kg \u00d7 8"]), ("Seated Row \u00b7 Cable", ["40 kg \u00d7 11"]),
          ("Incline Bicep Curl \u00b7 Dumbbell", ["15 kg \u00d7 9"]), ("Pec Deck Fly \u00b7 Machine", ["20 kg \u00d7 12"])]
THIRD = [(None, ["15 kg \u00d7 9"]), ("Pec Deck Fly \u00b7 Machine", ["20 kg \u00d7 12"]), ("Incline Bicep Curl \u00b7 Dumbbell", ["15 kg \u00d7 7"]),
         ("Decline Crunch", ["Bodyweight \u00d7 18", "Bodyweight \u00d7 15"]), ("Farmer's Walk", ["30 kg \u00d7 40"])]


class TestTheSets:
    @pytest.mark.parametrize("name, key", [("Bench Press \u00b7 Barbell", "bench"), ("Incline Bench Press \u00b7 Dumbbell", "incline"), ("Pull Up \u00b7 Plate", "pullups"),
                                           ("Incline Bicep Curl \u00b7 Dumbbell", "curl"), ("Seated Row \u00b7 Cable", "cable_row"), ("Triceps Pushdown \u00b7 Cable", "triceps"),
                                           ("Lateral Raise (Dumbbell)", "lateral"), ("Decline Crunch", "crunch"), ("Farmer's Walk", None), (None, None)])
    def test_his_apps_names(self, name, key) -> None:
        assert exercise_key(OWNER_PLAN, name) == key

    def test_scrolled_screenshots_are_one_workout(self) -> None:
        names = [n for n, _ in merged_blocks([FIRST, SECOND, THIRD])]
        assert names == ["Bench Press \u00b7 Barbell", "Bench Press \u00b7 Barbell", "Pull Up \u00b7 Plate", "Incline Bench Press \u00b7 Dumbbell", "Seated Row \u00b7 Cable",
                         "Incline Bicep Curl \u00b7 Dumbbell", "Pec Deck Fly \u00b7 Machine", "Incline Bicep Curl \u00b7 Dumbbell", "Decline Crunch", "Farmer's Walk"]

    def test_the_lines_it_would_log(self) -> None:
        lines, words, left = log_lines(OWNER_PLAN, merged_blocks([FIRST, SECOND, THIRD]))
        assert lines == ["bench 60kg x 10 80kg x 5 80kg x 5 75kg x 6", "pullups +10kg x 8 +10kg x 7", "incline 22kg x 9 22kg x 8", "cable_row 40kg x 11",
                         "curl 15kg x 9 15kg x 7", "pec_deck 20kg x 12", "crunch 18,15"]
        assert "Incline dumbbell press: 22 kg per hand x 9, 22 kg per hand x 8" in words and left == ["Farmer's Walk"]

    def test_they_are_logged_only_after_his_yes(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        logged = []
        reads = iter([{"day": None, "relative_day": "today", "blocks": [{"name": n, "sets": s} for n, s in FIRST]},
                      {"relative_day": None, "duration_minutes": None, "blocks": [{"name": n, "sets": s} for n, s in SECOND]}])
        screens = WorkoutScreenshot(w.core, user_id=U, read=lambda image: json.dumps(GOOD | next(reads)), today=lambda at: at.date(),
                                    settle=w.tasks.screenshot_proof, sessions=w.tasks.training_dates, plan=lambda: OWNER_PLAN,
                                    log=lambda text, at: logged.append(text) or "Logged.")
        card = screens.handle(U, (b"png-1", b"png-2"), MORNING + timedelta(hours=1))
        assert "counts as verified" in card.text and "Shall I log them?" in card.text and "- Bench press: 60 kg x 10, 80 kg x 5" in card.text
        assert [a.label for a in card.actions] == ["Yes, log them", "No"] and logged == []
        assert all(re.fullmatch(DM_ACTION_TEMPLATE, a.action_id) for a in card.actions)          # the buttons survive a restart's registration
        ident = card.actions[0].action_id.split(":")[2]
        assert screens.press(user_id=U, row_id=ident, action="sets_yes", now=MORNING) == "Logged."
        assert logged == ["log bench 60kg x 10 80kg x 5 80kg x 5 75kg x 6\nlog pullups +10kg x 8 +10kg x 7\nlog incline 22kg x 9 22kg x 8\n"
                          "log cable_row 40kg x 11\nlog curl 15kg x 9\nlog pec_deck 20kg x 12"]
        assert screens.press(user_id=U, row_id=ident, action="sets_yes", now=MORNING).startswith("That question is closed")

    def test_a_no_logs_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        _session(w)
        logged = []
        screens = WorkoutScreenshot(w.core, user_id=U, read=_reader(), today=lambda at: at.date(), settle=w.tasks.screenshot_proof,
                                    sessions=w.tasks.training_dates, plan=lambda: OWNER_PLAN, log=lambda text, at: logged.append(text))
        card = screens.handle(U, (b"png-1",), MORNING + timedelta(hours=1))
        ident = card.actions[1].action_id.split(":")[2]
        assert screens.press(user_id=U, row_id=ident, action="sets_no", now=MORNING).startswith("Then nothing is logged") and logged == []

    def test_the_lines_are_what_log_reads(self) -> None:
        from training.service import _parse_entry
        lines, _words, _left = log_lines(OWNER_PLAN, merged_blocks([FIRST, SECOND, THIRD]))
        parsed = {key: groups for key, _name, groups in (_parse_entry(OWNER_PLAN, line) for line in lines)}
        assert parsed["bench"] == [(60.0, [10]), (80.0, [5, 5]), (75.0, [6])] and parsed["pullups"] == [(10.0, [8, 7])]
        assert parsed["incline"] == [(22.0, [9, 8])] and parsed["crunch"] == [(None, [18, 15])]


def test_an_older_workout_is_logged_for_its_day_without_a_session(tmp_path) -> None:
    """D286: until then Claude typed such sets in by hand."""
    w = World(tmp_path)
    old = (MORNING - timedelta(days=12)).date()
    filed = []
    screens = WorkoutScreenshot(w.core, user_id=U, read=lambda image: json.dumps(GOOD | {"relative_day": None, "day": old.day, "month": old.month}), today=lambda at: at.date(),
                                settle=w.tasks.screenshot_proof, sessions=lambda days: days, plan=lambda: OWNER_PLAN, log=lambda text, at: None)
    assert "counts as a session" in screens.handle(U, (b"p",), MORNING)                       # nothing to log with: as before
    screens.log_past = lambda at, line, now: filed.append((at.date(), line)) or "ok"
    offer = screens.handle(U, (b"p",), MORNING)
    said = screens.press(user_id=U, row_id=offer.actions[0].action_id.split(":")[-1], action="sets_yes", now=MORNING)
    assert said == "Logged for that day." and filed and all(day == old for day, _ in filed)
