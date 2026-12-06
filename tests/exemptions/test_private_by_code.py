"""D133 (owner, 2026-12-06): "people could see or feel it" is approved by code. The device always stays private, so an exemption whose reason
says other people could see or feel it is approved without a model, before the appeal limits, for at most a day."""
from __future__ import annotations

from datetime import timedelta

import pytest

from exemptions.private import PRIVATE_AUTO_HOURS, is_seen_by_others
from infrastructure.time_format import parse_iso
from tests.exemptions.test_exemptions import WEARER
from tests.exemptions.test_judged_exemptions import APPROVE, DECLINE, ask, world

SEEN = "Theatre rehearsal: the costume is tight and the cage would be visible."


class TestTheWords:
    @pytest.mark.parametrize("text", [SEEN, "my partner could feel it when we dance", "people would see it through the leggings",
                                      "it shows through my trousers", "Could people see it in these jeans?", "the bulge is obvious",
                                      "Bylo by to vidět", "the cage could be seen under the clothes"])
    def test_these_say_others_could_see_or_feel_it(self, text) -> None:
        assert is_seen_by_others(text)

    @pytest.mark.parametrize("text", ["I have a rehearsal", "nobody would see it, I just want a break", "I can see why you said no",
                                      "I could feel tired tomorrow", "It won't be visible, but I want a break", "", None])
    def test_these_do_not(self, text) -> None:
        assert not is_seen_by_others(text)


class TestApprovedByCode:
    def test_no_model_is_asked_and_it_is_approved(self, tmp_path) -> None:
        w = world(tmp_path, DECLINE)
        ask(w, "social", 6)
        out = w.service.give_reason(WEARER, SEEN, w.at)
        row = w.exemption()
        assert row["status"] == "approved" and row["decided_by"] == "private" and w.model.prompts == []
        assert "private" in out.text

    def test_it_is_cut_to_a_day(self, tmp_path) -> None:
        w = world(tmp_path, DECLINE)
        ask(w, "social", 72)
        w.service.give_reason(WEARER, SEEN, w.at)
        row = w.exemption()
        assert row["decided_by"] == "private"
        assert parse_iso(row["expires_at"]) - parse_iso(row["decided_at"]) <= timedelta(hours=PRIVATE_AUTO_HOURS)

    def test_it_comes_before_the_appeal_limits(self, tmp_path) -> None:
        w = world(tmp_path, DECLINE, DECLINE)
        ask(w, "social", 6)
        w.service.give_reason(WEARER, "I have a rehearsal.", w.at)
        assert w.exemption()["status"] == "declined"
        w.at += timedelta(minutes=2)
        ask(w, "social", 6)
        w.service.give_reason(WEARER, SEEN, w.at)
        latest = w.q("SELECT * FROM wear_exemptions ORDER BY created_at DESC")[0]
        assert latest["status"] == "approved" and latest["decided_by"] == "private" and len(w.model.prompts) == 1   # only the first was judged

    def test_without_those_words_the_judge_still_decides(self, tmp_path) -> None:
        w = world(tmp_path, DECLINE)
        ask(w, "social", 6)
        w.service.give_reason(WEARER, "I have a rehearsal.", w.at)
        assert w.exemption()["decided_by"] == "judge" and w.model.prompts

    def test_it_is_not_counted_as_a_health_use(self, tmp_path) -> None:
        from exemptions.service import _health_like
        w = world(tmp_path, DECLINE)
        ask(w, "social", 6)
        w.service.give_reason(WEARER, SEEN, w.at)
        assert not _health_like(w.exemption())
