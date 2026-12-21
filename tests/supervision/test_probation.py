"""Owner, 2026-11-13: leaving Supervision Mode was too slow (from 0.00, about 24 perfect days in a row). Now a good check-in earns +0.02; leaving
supervision follows short-term Trust (tests/supervision/test_short_term.py). No network."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from trust_manager.checkin_scoring import CHECKIN_ANSWERED_WEIGHT, CHECKIN_MISSED_WEIGHTS, checkin_evidence_spec
from trust_manager.models import EvidenceType


class TestAGoodCheckInEarnsTrust:
    def test_it_matches_a_first_miss(self) -> None:
        kind, weight, confidence = checkin_evidence_spec("answered")
        assert kind is EvidenceType.CHECKIN_ANSWERED and weight == CHECKIN_ANSWERED_WEIGHT == -CHECKIN_MISSED_WEIGHTS[1] and confidence == 1.0

    def test_an_answered_check_in_is_an_event(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        e = Env(tmp_path, score=0.6)
        e.svc.tick(local(MON, 9))
        due = e.first_due()
        e.svc.tick(due)
        e.svc.on_user_message("wearer", "Worked on the project for two hours and went running.", due + timedelta(minutes=5))
        e.svc.tick(due + timedelta(minutes=6))
        assert len(e.events("check_in.answered")) == 1

    def test_the_evidence_raises_the_score(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        e = Env(tmp_path, score=0.6)
        before = e.tm.get_domain_state("d").score
        e.tm.record_check_in_evidence(check_in_id="c-1", trust_domain="d", kind="answered", now=local(MON, 10))
        e.tm.record_check_in_evidence(check_in_id="c-1", trust_domain="d", kind="answered", now=local(MON, 11))     # once per check-in
        assert abs(e.tm.get_domain_state("d").score - (before + CHECKIN_ANSWERED_WEIGHT)) < 1e-9

    def test_the_release_check_in_never_earns(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        e = Env(tmp_path, score=0.6)
        e.svc.open_release_check_in("How was today?", local(MON, 18))
        e.svc.on_user_message("wearer", "Good, worked and trained.", local(MON, 18, 5))
        e.svc.tick(local(MON, 18, 6))
        assert e.events("check_in.answered") == []


class TestHygiene:
    """Owner, 2026-11-13: hygiene Trust had no way up. (The way out of supervision is short-term Trust now: test_short_term.py.)"""

    def test_an_on_time_planned_opening_is_an_event_and_earns_trust(self, tmp_path) -> None:
        from tests.exemptions.test_exemption_opening import World
        from trust_manager.checkin_scoring import HYGIENE_ON_TIME_WEIGHT
        from trust_manager.models import EvidenceType
        w = World(tmp_path)
        w.service.hygiene_trust_domain = "hyg"
        w.service._allowance = lambda: (3, 20)
        card = w.service.start_hygiene("wearer-1", w.at)
        ident = card.actions[0].action_id.split(":")[2]
        w.service.press_hygiene("wearer-1", ident, "hopen", w.at)
        w.opening.state = SimpleNamespace(is_open=False, relocked_at=w.at + timedelta(minutes=15))
        w.service.end_early("wearer-1", ident, w.at + timedelta(minutes=16))
        assert w.q("SELECT COUNT(*) AS n FROM domain_events WHERE event_type = 'hygiene_opening.relocked_on_time'")[0]["n"] == 1
        assert HYGIENE_ON_TIME_WEIGHT == 0.04 and EvidenceType.HYGIENE_ON_TIME.value == "hygiene_on_time"

    def test_a_health_opening_or_a_late_one_is_no_event(self, tmp_path) -> None:
        from tests.exemptions.test_exemption_opening import World
        w = World(tmp_path)
        w.service.hygiene_trust_domain = "hyg"
        w.service._allowance = lambda: (3, 20)
        card = w.service.start_hygiene("wearer-1", w.at)
        ident = card.actions[0].action_id.split(":")[2]
        w.service.press_hygiene("wearer-1", ident, "hopen", w.at)
        w.opening.state = SimpleNamespace(is_open=False, relocked_at=w.at + timedelta(minutes=45))
        w.service.end_early("wearer-1", ident, w.at + timedelta(minutes=46))
        assert w.q("SELECT COUNT(*) AS n FROM domain_events WHERE event_type = 'hygiene_opening.relocked_on_time'")[0]["n"] == 0


    def test_a_double_opening_relocked_on_time_earns_two_steps(self, tmp_path) -> None:
        """Owner, 2026-12-21: a double opening uses two breaks, so it earns two steps."""
        import json
        from tests.exemptions.test_exemption_opening import World
        w = World(tmp_path)
        w.service.hygiene_trust_domain = "hyg"
        w.service._allowance = lambda: (3, 20)
        card = w.service.start_hygiene("wearer-1", w.at)
        ident = card.actions[0].action_id.split(":")[2]
        w.service.press_hygiene("wearer-1", ident, "hdouble", w.at)
        w.opening.state = SimpleNamespace(is_open=False, relocked_at=w.at + timedelta(minutes=35))
        w.service.end_early("wearer-1", ident, w.at + timedelta(minutes=36))
        rows = w.q("SELECT payload_json FROM domain_events WHERE event_type = 'hygiene_opening.relocked_on_time'")
        assert len(rows) == 1 and json.loads(rows[0]["payload_json"])["double"] is True

    def test_the_double_step_is_twice_the_single_one(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        from trust_manager.checkin_scoring import hygiene_on_time_weight
        e = Env(tmp_path, score=0.6)
        with e.core.transaction() as tx:
            single = e.tm._record_hygiene_on_time_in_transaction(tx, exemption_id="h-1", trust_domain="d", now=local(MON, 10))
            double = e.tm._record_hygiene_on_time_in_transaction(tx, exemption_id="h-2", trust_domain="d", now=local(MON, 11), double=True)
        assert single.raw_weight == hygiene_on_time_weight(0.6) and abs(double.raw_weight - 2 * single.raw_weight) < 0.011
        assert "double" in double.explanation


class TestAnExemptionEarnsLikeAHygieneOpening:
    """Owner, 2026-12-03: "any completed exemption wear should have the same benefits as a completed hygiene opening"."""

    def _settled(self, tmp_path, *, relock_hours, decided_by=None, category=None):
        from chaster_execution.temporary_opening import OpeningStatus
        from tests.exemptions.test_exemption_opening import NOW, World
        w = World(tmp_path)
        w.service.hygiene_trust_domain = "hyg"
        ident = w.approved(hours=6)
        if decided_by:
            w.q("UPDATE wear_exemptions SET decided_by = ? WHERE id = ?", (decided_by, ident))
        if category:
            w.q("UPDATE wear_exemptions SET category = ? WHERE id = ?", (category, ident))
        w.opening.state = OpeningStatus(is_open=False, relocked_at=NOW + timedelta(hours=relock_hours))
        w.back(ident, NOW + timedelta(hours=relock_hours, minutes=1))
        return w.q("SELECT payload_json FROM domain_events WHERE event_type = 'hygiene_opening.relocked_on_time'")

    def test_relocked_on_time_earns_the_same_step(self, tmp_path) -> None:
        import json
        rows = self._settled(tmp_path, relock_hours=5)
        assert len(rows) == 1 and json.loads(rows[0]["payload_json"])["kind"] == "exemption"

    def test_late_or_self_approved_earns_nothing(self, tmp_path) -> None:
        assert self._settled(tmp_path / "late", relock_hours=7) == []
        assert self._settled(tmp_path / "override", relock_hours=5, decided_by="wearer_override") == []

    def test_a_health_exemption_earns_nothing(self, tmp_path) -> None:
        assert self._settled(tmp_path / "health", relock_hours=5, category="health") == []
        assert self._settled(tmp_path / "judged", relock_hours=5, decided_by="judge_health") == []

    def test_the_trust_evidence_says_exemption(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        e = Env(tmp_path, score=0.6)
        before = e.tm.get_domain_state("d").score
        with e.core.transaction() as tx:
            ev = e.tm._record_hygiene_on_time_in_transaction(tx, exemption_id="x-1", trust_domain="d", now=local(MON, 10), kind="exemption")
        assert ev is not None and "exemption" in ev.explanation and e.tm.get_domain_state("d").score > before


class TestAVerifiedTaskEarnsLikeACheckIn:
    """Owner, 2026-11-17: "should tasks and workouts verified in Chaster count toward ending supervision, the same as an answered check-in?
    - yes"."""

    def _handler(self, e):
        from recovery_plan.repository import RecoveryPlanManager
        from system.penalty_policy import make_penalty_engine
        from system.startup import build_consumer_registry
        registry = build_consumer_registry(e.tm, make_penalty_engine(e.core), RecoveryPlanManager(e.core.db_path, core=e.core))
        [reg] = [r for r in registry._registrations["obedience.task_decided"] if r.consumer_name == "trust_manager"]
        return reg.handler

    def test_a_verified_task_raises_the_score_once(self, tmp_path) -> None:
        from tests.supervision.test_checkins import Env, local, MON
        from trust_manager.checkin_scoring import TASK_VERIFIED_WEIGHT
        e = Env(tmp_path, score=0.6)
        handler = self._handler(e)
        before = e.tm.get_domain_state("d").score

        def decided(task_id, status, outcome, domain="d", at=local(MON, 20)):
            with e.core.transaction() as tx:
                handler(tx, SimpleNamespace(payload={"obedience_task_id": task_id, "status": status, "outcome": outcome, "trust_domain": domain},
                                            occurred_at=at))
        decided("t1", "passed", "verified")
        decided("t1", "passed", "verified", at=local(MON, 21))                     # once per task
        decided("t2", "failed", "rejected")
        decided("t3", "passed", "verified", domain=None)                           # no domain wired: earns nothing
        assert TASK_VERIFIED_WEIGHT == CHECKIN_ANSWERED_WEIGHT
        assert abs(e.tm.get_domain_state("d").score - (before + TASK_VERIFIED_WEIGHT)) < 1e-9
        with e.core.transaction() as tx:
            assert tx.fetch_one("SELECT COUNT(*) AS n FROM trust_evidence WHERE evidence_type = 'task_verified'")["n"] == 1
