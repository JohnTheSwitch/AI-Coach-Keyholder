"""D110 (owner, 2026-12-05): PE only on Wednesday and Friday. A school exemption of a day or less on one of those days is approved by
code until the evening (D108), never by the model; on other days the judge decides as before."""
from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from tests.exemptions.test_exemptions import WEARER
from tests.exemptions.test_judged_exemptions import APPROVE, DECLINE, ask, world
from tests.system.test_penalty_pipeline import NOW

assert NOW.weekday() == 2                       # the fixture's day is a Wednesday


def pe_world(tmp_path, *answers, days=frozenset({2, 4})):
    w = world(tmp_path, *answers)
    w.service.local_zone = ZoneInfo("Europe/Prague")
    w.service.school_days = days
    return w


class TestPeDays:
    def test_school_on_a_pe_day_is_approved_by_code_until_the_evening(self, tmp_path) -> None:
        w = pe_world(tmp_path, DECLINE)
        ask(w, "work_school", 24)
        out = w.service.give_reason(WEARER, "PE class today.", w.at)
        row = w.exemption()
        assert row["status"] == "approved" and row["decided_by"] == "school_day" and w.model.prompts == []    # no model asked
        assert "PE day" in out.text and "until 18:00" in out.text

    def test_on_another_day_the_judge_decides(self, tmp_path) -> None:
        w = pe_world(tmp_path, DECLINE)
        w.at = NOW + timedelta(days=1)                                                    # Thursday
        ask(w, "work_school", 24)
        w.service.give_reason(WEARER, "PE class today.", w.at)
        assert w.exemption()["status"] == "declined" and w.model.prompts

    def test_other_categories_and_long_ones_still_go_to_the_judge(self, tmp_path) -> None:
        w = pe_world(tmp_path, APPROVE)
        ask(w, "social", 12)
        w.service.give_reason(WEARER, "Pool with friends.", w.at)
        assert w.exemption()["decided_by"] == "judge"
        w2 = pe_world(tmp_path / "trip", APPROVE)
        ask(w2, "work_school", 72)
        w2.service.give_reason(WEARER, "School trip.", w2.at)
        assert w2.exemption()["decided_by"] == "judge"

    def test_no_school_days_set_means_no_change(self, tmp_path) -> None:
        w = pe_world(tmp_path, APPROVE, days=frozenset())
        ask(w, "work_school", 24)
        w.service.give_reason(WEARER, "PE class today.", w.at)
        assert w.exemption()["decided_by"] == "judge" and w.model.prompts

    def test_a_pe_day_exemption_relocked_on_time_still_earns(self, tmp_path) -> None:
        """It is a judged-like approval, not a health one, so D105's hygiene step applies."""
        from exemptions.service import _earns_on_time
        w = pe_world(tmp_path, APPROVE)
        ask(w, "work_school", 24)
        w.service.give_reason(WEARER, "PE class today.", w.at)
        assert _earns_on_time(w.exemption())
