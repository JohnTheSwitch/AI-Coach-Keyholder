"""D201 (live, 2026-12-13): a wearer's release opened while they were out; asked for their free weekend opening during it, they were refused, relocked within
3 hours and got a late-relock finding. Every example here is invented. No network, no model."""

from __future__ import annotations

from datetime import timedelta

import pytest

from conversation_engine.guardrails import ENGLISH_BEHAVIOR_RULES
from exemptions.service import RELEASE, release_to_partner, set_partner_weekend
from infractions.signals import withdraw_finding
from system.wearer_requests import says_done
from tests.exemptions.test_partner_release import NOW, SAT_0000, U, Opening, PipelineWorld, bal, rows, weekend_service

OPENED = SAT_0000 + timedelta(hours=13)


def _release(core, *, ended=False, spend=True):
    with core.transaction() as tx:
        tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, requested_at, decided_at, decided_by, expires_at, hours, category, kind, "
                   "opening_claimed_at, opened_at, opening_outcome, opening_lock_id, end_reason, relocked_at, ended_at) "
                   "VALUES ('rel', ?, ?, ?, ?, ?, ?, ?, 2, 'other', 'exemption', ?, ?, 'opened', 'lock', ?, ?, ?)",
                   (U, "ended" if ended else "approved", OPENED.isoformat(), OPENED.isoformat(), OPENED.isoformat(), RELEASE,
                    (OPENED + timedelta(hours=2)).isoformat(), OPENED.isoformat(), OPENED.isoformat(),
                    "relocked_late" if ended else None, (OPENED + timedelta(hours=2, minutes=25)).isoformat() if ended else None,
                    (OPENED + timedelta(hours=2, minutes=25)).isoformat() if ended else None))
        if spend:
            tx.execute("INSERT INTO token_ledger (id, user_id, delta, entry_type, reason_code, authorization_decision_id, created_at) "
                       "VALUES ('spent', ?, -1, 'spend', 'single_barrier_release', 'rel', ?)", (U, OPENED.isoformat()))


class TestTheReleaseBecomesTheFreeOpening:
    def test_asked_during_it(self, tmp_path) -> None:
        w = PipelineWorld(tmp_path)
        set_partner_weekend(w.core, U, True, NOW)
        s = weekend_service(w.core, Opening())
        _release(w.core)
        before = bal(w.core)
        said = s.start_partner(U, OPENED + timedelta(hours=1, minutes=30))
        assert "now your free weekend opening" in said.text and "Your release token is back" in said.text and said.actions
        [row] = rows(w.core, "SELECT expires_at, hours FROM wear_exemptions WHERE id = 'rel'")
        assert row["hours"] == 3 and row["expires_at"].startswith((OPENED + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M"))
        assert bal(w.core) == before + 1 and len(rows(w.core, "SELECT 1 FROM partner_free_releases WHERE exemption_id = 'rel'")) == 1
        assert "now your free weekend opening" not in s.start_partner(U, OPENED + timedelta(hours=1, minutes=40)).text       # only once

    def test_one_already_over_and_relocked_within_three_hours(self, tmp_path) -> None:
        w = PipelineWorld(tmp_path)
        _release(w.core, ended=True)
        assert release_to_partner(w.core, "rel", now=OPENED + timedelta(days=1)) == OPENED + timedelta(hours=3)
        [row] = rows(w.core, "SELECT end_reason FROM wear_exemptions WHERE id = 'rel'")
        assert row["end_reason"] == "relocked_on_time"
        assert release_to_partner(w.core, "rel", now=OPENED + timedelta(days=1)) is None

    def test_not_for_another_kind_of_opening(self, tmp_path) -> None:
        w = PipelineWorld(tmp_path)
        _release(w.core, spend=False)
        with w.core.transaction() as tx:
            tx.execute("UPDATE wear_exemptions SET decided_by = 'partner' WHERE id = 'rel'")
        assert release_to_partner(w.core, "rel", now=OPENED) is None


def test_a_finding_withdrawn_tells_them_why(tmp_path) -> None:
    w = PipelineWorld(tmp_path)
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO infraction_signals (id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, created_at) "
                   "VALUES ('sig', ?, 'exemption_overrun', 'rel', 'hygiene', 'Relocked late.', 'waiting', ?, 'inc', ?)", (U, NOW.isoformat(), NOW.isoformat()))
    assert withdraw_finding(w.core, "sig", reason="You relocked in time.", now=NOW)
    [row] = rows(w.core, "SELECT status, cleared_reason FROM infraction_signals WHERE id = 'sig'")
    assert (row["status"], row["cleared_reason"]) == ("cleared", "claude_cleared")
    [note] = rows(w.core, "SELECT text FROM notifications WHERE dedupe_key = 'infraction:claude:sig'")
    assert note["text"] == "Claude reviewed it: You relocked in time. It doesn't count."
    assert not withdraw_finding(w.core, "sig", reason="again", now=NOW)


@pytest.mark.parametrize("text", ["Hello Sir, I have finished my exercise task for the day", "Sir, my workout task is done", "I finished today's training task"])
def test_the_workout_task_in_their_words(text) -> None:
    assert says_done(text, workout=True)


def test_the_chat_never_mocks_an_explanation() -> None:
    assert "never mock or dismiss it" in ENGLISH_BEHAVIOR_RULES and "Never decide yourself whether they broke a rule" in ENGLISH_BEHAVIOR_RULES


def test_a_report_about_the_chaster_app_is_no_status_question() -> None:
    from chaster.llm_tools import is_chaster_status_query
    assert not is_chaster_status_query("Your earlier message only reached me now, not at the same time as the others. Maybe the Chaster app was slow.")
    assert is_chaster_status_query("chaster status") and is_chaster_status_query("How much time is left on Chaster?")


class TestCountedAfterwards:
    """D309 (live, 2026-12-26): asked after the release whether it counts as the weekly time too; the model gave no answer. Invented words."""
    SAID = "We were together during my release, Mistress. Should it count as my weekly time with my wife too?"

    @pytest.mark.parametrize("text, yes", [(SAID, True), ("I'd say this release counts as our partner release", True), ("Does my release count against my weekly time?", False),
                                           ("When is my release?", False), ("Count my reps, please", False), ("My release shouldn't count as the weekend release", False)])
    def test_the_words(self, text, yes) -> None:
        from exemptions.service import counts_as_partner_time
        assert counts_as_partner_time(text) is yes

    def test_it_counts_once_and_the_token_is_back(self, tmp_path) -> None:
        w = PipelineWorld(tmp_path)
        s = weekend_service(w.core, Opening())
        _release(w.core, ended=True)
        at, before = OPENED + timedelta(hours=8), bal(w.core)
        assert s.count_as_partner(U, self.SAID, at) is None                              # without the switch nothing changes
        set_partner_weekend(w.core, U, True, NOW)
        assert s.count_as_partner(U, self.SAID, OPENED + timedelta(days=3)) is None      # another day: that weekend is over
        assert "token you spent on it is back" in s.count_as_partner(U, self.SAID, at).text and bal(w.core) == before + 1
        assert s.count_as_partner(U, self.SAID, at) is None and not s.count_missed(U, [self.SAID], at) and bal(w.core) == before + 1

    def test_one_the_model_answered_is_made_good(self, tmp_path) -> None:
        w = PipelineWorld(tmp_path)
        s = weekend_service(w.core, Opening())
        set_partner_weekend(w.core, U, True, NOW)
        _release(w.core, ended=True)
        assert not s.count_missed(U, ["good morning"], OPENED + timedelta(hours=8)) and s.count_missed(U, ["hi", self.SAID], OPENED + timedelta(hours=8))
        [note] = rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'exemption:counted:%'")
        assert "count as both" in note["text"] and "is back" in note["text"]
