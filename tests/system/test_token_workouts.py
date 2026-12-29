"""D273 (owner, 2026-12-22): every token needs one full upper-body and one full leg workout, from the relock after his next release."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path

import pytest

from infrastructure.time_format import iso
from obedience.service import get_training_rows
from release_engine.token_workouts import CLEAN_FACTOR, TokenWorkouts
from system.daily_evaluation import correct_days_as_paused
from system.keyholder_lock_source import get_relocked_since
from tests.system.test_daily_evaluation import CFG, MON, U, World, local

T = "training:"


def rule(w, *, release=None, relock=None) -> TokenWorkouts:
    return TokenWorkouts(w.core, user_id=U, local=CFG.local, sessions=lambda a, b: get_training_rows(w.core, U, a, b),
                         last_release=lambda: release, relocked_since=lambda at: relock)


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    before = MON - timedelta(days=1)
    world.task.workouts = rule(world, release=("r", local(before, 17)), relock=local(before, 19))
    world.task.workouts.arm(local(before, 8))
    assert world.task.workouts.start_if_relocked(local(before, 20))
    return world


def session(w, d: date, key: str, status="passed", outcome="verified", decided=None) -> None:
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, outcome, decided_at) "
                   "VALUES (?, ?, ?, ?, 'x', ?, ?, ?, ?, ?)", (f"o{d}{key}", U, d.isoformat(), T + key, iso(local(d, 8)), status, iso(local(d, 8)), outcome,
                                                               iso(decided or local(d, 20))))


def set_pool(w, value: str) -> None:
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES (?, ?, 'x') ON CONFLICT(user_id) DO UPDATE SET pool = excluded.pool", (U, value))


def evening(w, d: date) -> dict:
    w.task.run(local(d + timedelta(days=1), 0, 5))
    return w.rows()[-1]


def day(n: int) -> date:
    return MON + timedelta(days=n)


def test_nothing_changes_before_the_relock_after_the_next_release(tmp_path) -> None:
    world = World(tmp_path)
    old = ("old", local(MON - timedelta(days=9), 17))
    for release, relock in ((None, None), (old, local(MON - timedelta(days=8), 9)), (("new", local(MON, 9)), None)):
        world.task.workouts = r = rule(world, release=release, relock=relock)
        r.arm(local(MON - timedelta(days=1), 8))
        assert not r.start_if_relocked(local(MON, 10)) and not r.in_force(day(5)) and r.waits_for(local(MON, 10)) is None
    session(world, MON, "upper")
    set_pool(world, "0.9")
    row = evening(world, MON)
    clean = D(row["progress"]) - D("0.15")
    assert row["tokens_earned"] == 1 and D("0.2") < clean < D("0.29")          # the older rule in full, a token without legs


def test_the_start_is_told_once(w) -> None:
    assert not w.task.workouts.start_if_relocked(local(day(1), 9))
    with w.core.transaction() as tx:
        assert len(tx.fetch_all("SELECT 1 FROM notifications WHERE kind = 'token_workouts'")) == 1


def test_points_wait_until_both_are_done_and_one_pair_pays_one_token(w) -> None:
    set_pool(w, "2.5")
    session(w, day(0), "upper")
    first = evening(w, day(0))
    assert first["tokens_earned"] == 0 and w.pool() > D("3")
    assert w.task.get_token_waits_for(local(day(1), 9)) == "a full leg workout"
    session(w, day(1), "short:legs_a_short")
    assert evening(w, day(1))["tokens_earned"] == 0                            # a short one is no half of the pair
    session(w, day(2), "legs_b")
    assert evening(w, day(2))["tokens_earned"] == 1 and w.pool() > D("2")      # one, though the points were enough for more
    assert w.task.get_token_waits_for(local(day(3), 9)) == "a full upper body workout and a full leg workout"
    assert evening(w, day(3))["tokens_earned"] == 0


def test_what_a_day_is_worth(w) -> None:
    plain = D(evening(w, day(0))["progress"])
    session(w, day(1), "upper"), session(w, day(2), "legs_a"), session(w, day(3), "short:upper_short")
    got = [D(evening(w, day(n))["progress"]) for n in (1, 2, 3)]
    assert plain < D("0.286") * CLEAN_FACTOR + D("0.001")
    for value, points in zip(got, ("0.50", "0.60", "0.25")):
        assert abs(value - plain - D(points)) < D("0.01")


def test_a_workout_counts_on_a_paused_day_and_after_a_late_vote(w) -> None:
    w.task.plans_on = lambda d: d == day(0)
    session(w, day(0), "upper")
    row = evening(w, day(0))
    assert row["paused"] == 1 and w.pool() == D("0.50")
    session(w, day(1), "legs_a", status="submitted", outcome=None)
    evening(w, day(1))
    before = w.pool()
    with w.core.transaction() as tx:
        tx.execute("UPDATE obedience_tasks SET status = 'passed', outcome = 'verified' WHERE local_date = ?", (day(1).isoformat(),))
    assert evening(w, day(2))["tokens_earned"] == 1                           # the late half completes the pair
    assert w.pool() + 1 > before + D("0.60")
    evening(w, day(3))
    with w.core.transaction() as tx:
        assert len(tx.fetch_all("SELECT 1 FROM token_workouts")) == 2          # each counted once


def test_a_workout_counts_on_a_day_with_an_incident(w, monkeypatch) -> None:
    from dataclasses import replace
    real = w.task._facts
    monkeypatch.setattr(w.task, "_facts", lambda d: replace(real(d), violations=1, any_violations=1))
    session(w, day(0), "legs_a")
    row = evening(w, day(0))
    assert not row["clean"] and D(row["progress"]) == D("0.60") == w.pool()


def test_four_paid_workouts_in_seven_days(w) -> None:
    for n in range(5):
        session(w, day(n), "upper")
    counted = w.task.workouts.for_day(day(4))
    assert [r[3] for r in counted.rows] == [D("0.50")] * 4 + [D(0)]


def test_illness_for_a_week_waives_the_pair_and_plans_do_not(w) -> None:
    session(w, day(0), "upper", "cancelled", "health_or_safety")
    assert not w.task.workouts.for_day(day(6)).waived
    session(w, day(4), "legs_a", "cancelled", "plans")
    assert w.task.workouts.for_day(day(7)).waived and w.task.workouts.for_day(day(7)).waits_for is None
    session(w, day(8), "upper")
    assert not w.task.workouts.for_day(day(8)).waived
    session(w, day(9), "legs_a", "cancelled", "plans")
    assert not w.task.workouts.for_day(day(30)).waived


def test_a_token_that_waited_28_days_comes_without_a_pair(w) -> None:
    set_pool(w, "1.5")
    earned = [evening(w, day(n))["tokens_earned"] for n in range(31)]
    assert sum(earned) == 1 and earned.index(1) in (28, 29)


def test_a_day_corrected_to_paused_keeps_the_workout(w) -> None:
    session(w, day(0), "upper")
    evening(w, day(0))
    assert correct_days_as_paused(w.core, U, [day(0)], reason="x", now=local(day(1), 9)) == [day(0).isoformat()]
    assert w.pool() == D("0.50")


def test_the_relock_is_a_new_lock_or_the_same_one_a_day_later(w) -> None:
    def read(at, lock) -> None:
        with w.core.transaction() as tx:
            tx.execute("INSERT INTO managed_lock_observations (id, lock_id, outcome, source, status, fetched_at, created_at) "
                       "VALUES (?, ?, 'observed', 'keyholder_search', 'locked', ?, ?)", (f"{lock}{at}", lock, iso(at), iso(at)))
    release = local(day(0), 19)
    read(local(day(0), 18), "a")
    read(local(day(0), 20), "a")
    assert get_relocked_since(w.core, release) is None
    read(local(day(0), 21), "b")
    assert get_relocked_since(w.core, release) == local(day(0), 21)
    later = local(day(3), 19)
    read(local(day(3), 20), "b")
    assert get_relocked_since(w.core, later) is None
    read(local(day(4), 20), "b")
    assert get_relocked_since(w.core, later) == local(day(4), 20)
    from system.keyholder_lock_source import get_new_lock_since
    assert get_new_lock_since(w.core, local(day(0), 20)) == local(day(0), 21) and get_new_lock_since(w.core, later) is None


def test_his_install_only() -> None:
    text = (Path(__file__).parent.parent.parent / "system" / "composition.py").read_text(encoding="utf-8")
    assert "if out.daily.release_forecast:                                     # D273" in text and "clock.now()" not in text[text.index("# D273"):]


def test_the_first_evaluation_pass_arms_it(tmp_path) -> None:
    """Live, 2026-12-23: armed in the wiring, where the clock may be None, it stopped the bot at startup."""
    world = World(tmp_path)
    world.task.workouts = rule(world)
    world.task.run(local(MON, 8))
    assert not world.task.workouts.in_force(day(1))
    world.task.workouts = rule(world, release=("r", local(MON, 9)), relock=local(MON, 20))
    world.task.run(local(MON, 21))
    assert world.task.workouts.in_force(day(1)) and not world.task.workouts.in_force(day(0))


def test_set_back_it_waits_for_the_next_lock_and_the_end_of_a_health_break(w) -> None:
    """D318 (owner, 2026-12-29): off for the trial lock he wears, back with his next lock once he can work out again."""
    from system.keyholder_lock_source import get_new_lock_since
    seen = {"lock": None, "resting": True, "rested": None}

    def again() -> TokenWorkouts:
        return TokenWorkouts(w.core, user_id=U, local=CFG.local, sessions=lambda a, b: get_training_rows(w.core, U, a, b),
                             last_release=lambda: ("r", local(MON - timedelta(days=1), 17)), relocked_since=lambda at: local(MON - timedelta(days=1), 19),
                             rearm_at=local(MON, 9), new_lock_since=lambda at: seen["lock"], resting=lambda now: seen["resting"], rested_at=lambda: seen["rested"])
    assert w.task.workouts.in_force(day(1))
    w.task.workouts = r = again()
    r.arm(local(MON, 10))
    assert not r.in_force(day(1)) and r.waits_for(local(day(1), 10)) is None
    seen["resting"] = False
    assert not r.start_if_relocked(local(MON, 11))                                       # still the lock he wore then
    seen.update(lock=local(day(2), 12), resting=True)
    assert not r.start_if_relocked(local(day(2), 13))                                    # locked anew, but on a health break
    seen.update(resting=False, rested=local(day(4), 12))
    assert r.start_if_relocked(local(day(4), 13)) and r.start_day() == day(4)
    r.arm(local(day(5), 9))
    assert r.in_force(day(5)) and not r.start_if_relocked(local(day(5), 9))              # set back once only
    with w.core.transaction() as tx:
        assert len(tx.fetch_all("SELECT 1 FROM notifications WHERE kind = 'token_workouts'")) == 2
    assert get_new_lock_since(w.core, local(MON, 9)) is None                             # no lock was known then


def test_after_the_set_back_a_release_and_relock_start_it_too(w) -> None:
    r = w.task.workouts = TokenWorkouts(w.core, user_id=U, local=CFG.local, sessions=lambda a, b: [], last_release=lambda: ("n", local(day(1), 9)),
                                        relocked_since=lambda at: local(day(1), 20), rearm_at=local(MON, 9))
    r.arm(local(MON, 10))
    assert r.start_if_relocked(local(day(1), 21)) and r.start_day() == day(1)
