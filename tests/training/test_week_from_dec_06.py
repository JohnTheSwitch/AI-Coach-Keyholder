"""D135 (owner, 2026-12-06: "On Saturdays I now started having dates ... Sundays are the better option for upper body workouts"; "Mondays are
only short legs and Thursdays only short upper"; chose "Both, each optional", make-ups "Same split", week bonus "Full + one short")."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace


from tests.lines.test_lines import core
from tests.obedience.test_obedience import U
from training.plan import OWNER_PLAN, plan_summary
from training.service import TrainingPlan

MON, TUE, WED, THU, FRI, SAT, SUN = (date(2026, 12, 7 + k) for k in range(7))


def his(tmp_path, outcomes=None, slept_badly=()):
    outcomes = {} if outcomes is None else outcomes
    p = TrainingPlan(core(tmp_path), user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date())
    p.outcome_on = lambda d: outcomes.get(d)
    p.done_on = lambda d: outcomes.get(d, {}).get("status") == "passed"
    p.short_night = lambda d: d in slept_badly
    return p


def test_the_new_week(tmp_path) -> None:
    assert (OWNER_PLAN.legs_day, OWNER_PLAN.upper_day, OWNER_PLAN.busy_days) == (4, 6, (1, 2, 5))
    p = his(tmp_path)
    assert p.day_task(FRI).key.startswith("training:legs") and p.day_task(SUN).key == "training:upper"
    for d in (TUE, WED, SAT):
        assert p.day_task(d) is None                                       # Saturday is for dates now
    mon, thu = p.day_task(MON), p.day_task(THU)
    assert mon.optional and mon.key.startswith("training:short:legs_") and mon.key.endswith("_short")
    assert thu.optional and thu.key == "training:short:upper_short"
    assert "week bonus needs one" in mon.details


def test_both_short_days_come_every_week(tmp_path) -> None:
    p = his(tmp_path)
    for week in range(3):
        assert p.day_task(date.fromordinal(MON.toordinal() + 7 * week)).key.startswith("training:short:legs_")
        assert p.day_task(date.fromordinal(THU.toordinal() + 7 * week)).key == "training:short:upper_short"


def test_no_monday_question_any_more(tmp_path) -> None:
    p = his(tmp_path)
    p.tick(datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc))
    with p._core.transaction() as tx:
        assert tx.fetch_one("SELECT 1 FROM training_weeks WHERE asked_at IS NOT NULL") is None


def test_a_short_night_drops_the_optional_session(tmp_path) -> None:
    assert his(tmp_path, slept_badly={MON}).day_task(MON) is None


def test_a_missed_leg_day_is_made_up_on_monday(tmp_path) -> None:
    outcomes = {}
    p = his(tmp_path, outcomes)
    p.day_task(FRI)
    outcomes[FRI.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    monday = p.day_task(date(2026, 12, 14))
    assert not monday.optional and monday.key.startswith("training:legs_") and "Make-up" in monday.details


def test_a_missed_upper_day_waits_for_thursday_not_monday(tmp_path) -> None:
    outcomes = {}
    p = his(tmp_path, outcomes)
    p.day_task(SUN)
    outcomes[SUN.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    monday = p.day_task(date(2026, 12, 14))
    assert monday.optional and monday.key.startswith("training:short:legs_")   # Monday stays short legs ("Same split")
    thursday = p.day_task(date(2026, 12, 17))
    assert thursday.key == "training:upper" and "Make-up" in thursday.details


def test_the_summary_names_both(tmp_path) -> None:
    text = plan_summary(OWNER_PLAN)
    assert "Friday: the full leg day" in text and "Sunday: the full upper-body day" in text
    assert "Optional short sessions: Monday legs, Thursday upper body" in text


class TestWeekBonus:
    @staticmethod
    def complete(monkeypatch, planned, outcomes) -> bool:
        import obedience.service
        import training.service
        from system.daily_evaluation import DailyEvaluationTask
        monkeypatch.setattr(training.service, "get_planned_sessions", lambda *a: planned)
        monkeypatch.setattr(obedience.service, "get_training_outcomes", lambda *a: outcomes)
        return DailyEvaluationTask._week_complete(SimpleNamespace(_core=None, _user=U), SUN)

    PLANNED = {MON.isoformat(): "legs_a_short", THU.isoformat(): "upper_short", FRI.isoformat(): "legs_b", SUN.isoformat(): "upper"}
    OK = {"status": "passed", "outcome": "verified"}
    SKIPPED = {"status": "skipped", "outcome": "deadline"}

    def test_full_sessions_and_one_short_one_earn_it(self, monkeypatch) -> None:
        outcomes = {MON.isoformat(): self.SKIPPED, THU.isoformat(): self.OK, FRI.isoformat(): self.OK, SUN.isoformat(): self.OK}
        assert self.complete(monkeypatch, self.PLANNED, outcomes)

    def test_no_short_one_means_no_bonus(self, monkeypatch) -> None:
        outcomes = {MON.isoformat(): self.SKIPPED, THU.isoformat(): self.SKIPPED, FRI.isoformat(): self.OK, SUN.isoformat(): self.OK}
        assert not self.complete(monkeypatch, self.PLANNED, outcomes)

    def test_a_missed_full_session_still_means_no_bonus(self, monkeypatch) -> None:
        outcomes = {MON.isoformat(): self.OK, THU.isoformat(): self.OK, FRI.isoformat(): self.SKIPPED, SUN.isoformat(): self.OK}
        assert not self.complete(monkeypatch, self.PLANNED, outcomes)

    def test_with_one_short_session_a_week_the_rule_is_as_before(self, monkeypatch) -> None:
        planned = {THU.isoformat(): "upper_short", FRI.isoformat(): "legs_b", SAT.isoformat(): "upper"}
        outcomes = {THU.isoformat(): self.SKIPPED, FRI.isoformat(): self.OK, SAT.isoformat(): self.OK}
        assert not self.complete(monkeypatch, planned, outcomes)
        outcomes[THU.isoformat()] = self.OK
        assert self.complete(monkeypatch, planned, outcomes)
