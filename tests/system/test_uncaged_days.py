"""D140 (owner, 2026-12-07: "Scale by caged hours, but not the part of the tokens that I deserved (like workout). Only scale the ones like
tokens for a clean day etc."): live, Fri 4 Dec a school exemption kept him out of the cage about 20 hours and the day still counted in full."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from infrastructure.time_format import iso
from release_engine.token_pool import apply_day
from system.daily_evaluation import CLEAN_WEEK_BONUS, DayFacts
from tests.system.test_daily_evaluation import MON, TUE, U, World, local


def exempt(w, opened, relocked, *, kind="exemption", category="social", by="judge", n=[0]):
    n[0] += 1
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO wear_exemptions (id, user_id, kind, category, hours, status, created_at, decided_by, opened_at, relocked_at) "
                   "VALUES (?, ?, ?, ?, 12, 'ended', ?, ?, ?, ?)",
                   (f"x{n[0]}", U, kind, category, iso(opened), by, iso(opened), iso(relocked) if relocked else None))


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def progress(w):
    return Decimal(w.rows()[-1]["progress"])


def test_a_day_half_out_of_the_cage_earns_half_the_clean_day_progress(tmp_path) -> None:
    full = World(tmp_path / "a")
    full.task.run(local(TUE, 1))
    half = World(tmp_path / "b")
    exempt(half, local(MON, 6), local(MON, 18))
    half.task.run(local(TUE, 1))
    assert progress(half) == (progress(full) / 2).quantize(Decimal("0.000001"))
    assert half.rows()[-1]["clean"] == 1 and half.streak() == full.streak()                   # streak kept, never a cost


def test_overlaps_count_once_and_the_rest_of_the_day_counts(w) -> None:
    exempt(w, local(MON, 6), local(MON, 12))
    exempt(w, local(MON, 10), local(MON, 18))
    assert w.task._caged(iso(local(MON)), iso(local(TUE)), local(MON), local(TUE)) == Decimal("0.5")


def test_an_exemption_still_open_counts_to_the_end_of_the_day_and_one_from_yesterday_from_midnight(w) -> None:
    exempt(w, local(MON, 18), None)
    assert w.task._caged(iso(local(MON)), iso(local(TUE)), local(MON), local(TUE)) == Decimal("0.75")
    w2_lo, w2_hi = local(TUE), local(TUE) + timedelta(days=1)
    assert w.task._caged(iso(w2_lo), iso(w2_hi), w2_lo, w2_hi) == Decimal("0")


def test_health_and_hygiene_are_never_scaled(w) -> None:
    exempt(w, local(MON, 6), local(MON, 18), category="health")
    exempt(w, local(MON, 6), local(MON, 18), category="other", by="judge_health")
    exempt(w, local(MON, 6), local(MON, 7), kind="hygiene", category=None, by="allowance")
    assert w.task._caged(iso(local(MON)), iso(local(TUE)), local(MON), local(TUE)) == Decimal(1)


def test_what_he_earned_is_not_scaled() -> None:
    facts = DayFacts(goals_assigned=0, goals_met=0, check_ins_due=0, check_ins_ok=0, violations=0, training_full=1, sleep=Decimal("0.08"),
                     clean_week=True, caged=Decimal("0.25"))
    earned = facts.training_bonus - CLEAN_WEEK_BONUS * Decimal("0.25")
    out = apply_day(0, 1, 1, 1, bonus=facts.training_bonus, scale=facts.caged)
    base = apply_day(0, 1, 1, 1).progress
    assert out.progress == (base * Decimal("0.25") + CLEAN_WEEK_BONUS * Decimal("0.25") + earned).quantize(Decimal("0.000001"))
    assert earned == Decimal("0.15") + Decimal("0.08")                                        # the workout and the sleep, in full


def test_scale_is_a_share() -> None:
    with pytest.raises(ValueError):
        apply_day(0, 1, 1, 1, scale=Decimal("1.5"))
