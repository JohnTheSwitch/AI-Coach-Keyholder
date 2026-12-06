"""Owner, 2026-12-06 ("make sure that every workout can be fully and properly logged, even the weighted pull ups"): sets at different
weights, added weight on body-weight work, exercises outside the plan, and a whole workout in one message."""

from __future__ import annotations

from datetime import datetime, timezone

from application.service import _is_log_message
from tests.training.test_training import U, plan

NOW = datetime(2026, 12, 6, 15, 0, tzinfo=timezone.utc)


def logs(p, key):
    with p._core.transaction() as tx:
        return [(r["weight"], r["reps"], r["raised_to"]) for r in tx.fetch_all(
            "SELECT weight, reps, raised_to FROM training_logs WHERE exercise = ? ORDER BY weight", (key,))]


def test_weighted_pull_ups(tmp_path) -> None:
    p = plan(tmp_path)
    text = p.log(U, "log pullups +15 7,6,5", NOW).text
    assert "body weight + 15 kg" in text and p.weight("pullups") == 15
    assert "next time body weight + 17.5 kg" in p.log(U, "log pullups +15 8,8,8", NOW).text
    assert p.weight("pullups") == 17.5
    assert "Pull-ups: 3 x 5-8, body weight + 17.5 kg" in p.day_task(datetime(2026, 11, 15).date()).details   # the upper day shows it
    assert "make it harder" in p.log(U, "log pullups 8,8,8", NOW).text and p.weight("pullups") == 0       # body weight only again
    assert "+15" not in p.log(U, "log pullups 15kg 7,6", NOW).text and p.weight("pullups") == 15


def test_sets_at_different_weights(tmp_path) -> None:
    p = plan(tmp_path)
    text = p.log(U, "log bench 60x10 75x5 75x4 60x10", NOW).text
    assert "Stay at this weight until every set reaches 8" in text and "lighter ones are kept as warm-up or back-off" in text
    assert logs(p, "bench") == [(60.0, "10,10", None), (75.0, "5,4", None)] and p.weight("bench") == 75
    assert "next time 77.5 kg" in p.log(U, "log bench 75kg x 8, 75 kg x 8, 60x12", NOW).text
    assert "next time 22.5 per hand" in p.log(U, "log incline 20x12 20x12 20x12", NOW).text
    assert p.log(U, "log bench 72,5 6,6", NOW).text.startswith("Logged: Bench press") and p.weight("bench") == 72.5


def test_a_single_pair_is_sets_by_reps_unless_it_can_only_be_a_weight(tmp_path) -> None:
    p = plan(tmp_path)
    assert "How much weight?" in p.log(U, "log bench 3x8", NOW).text                  # 3 sets of 8, no weight
    assert p.log(U, "log bench 80x3", NOW).text.startswith("Logged") and logs(p, "bench") == [(80.0, "3", None)]


def test_exercises_outside_the_plan_are_kept(tmp_path) -> None:
    p = plan(tmp_path)
    assert "isn't in your plan" in p.log(U, "log hammer curl 12 10,10", NOW).text
    assert logs(p, "hammer curl") == [(12.0, "10,10", None)]
    assert "isn't in your plan" in p.log(U, "log dips 10,8", NOW).text and logs(p, "dips") == [(None, "10,8", None)]


def test_a_whole_workout_in_one_message(tmp_path) -> None:
    p = plan(tmp_path)
    message = "log\nbench 75x5 75x4 60x10\npullups +15 7,6,5\nincline 20 10,8\npec deck 18 8\nnonsense"
    assert _is_log_message(message)
    reply = p.log(U, message, NOW).text.split("\n")
    assert len(reply) == 5 and reply[0].startswith("Logged: Bench press") and "couldn't read" in reply[4]
    assert reply[3].startswith("Logged: Pec deck fly") and p.weight("pec_deck") == 18
    assert p.weight("pullups") == 15 and p.weight("incline") == 20
    two = p.log(U, "log squat 95 10,12,10\nlog calf 70 16,20,20", NOW).text.split("\n")
    assert "next time 97.5 kg" in two[0] and two[1].startswith("Logged: Calf raise")


def test_what_counts_as_a_log_message() -> None:
    assert _is_log_message("log bench 75 5,4") and _is_log_message("Log:\nbench 75 5,4")
    assert not _is_log_message("log") and not _is_log_message("login problems") and not _is_log_message("hello")


def test_his_pec_deck_is_in_the_upper_session(tmp_path) -> None:
    """Owner, 2026-12-06 ("I added the pec decks myself and want them to be there"; chose "1 x 8-12")."""
    p = plan(tmp_path)
    details = p.day_task(datetime(2026, 11, 15).date()).details                       # the test plan's upper day
    assert "Pec deck fly: 1 x 8-12, 18 kg" in details
    assert details.index("Biceps curl") < details.index("Pec deck fly") < details.index("Lateral raise")
    assert "next time 22 kg" in p.log(U, "log pec deck 18 12", NOW).text
