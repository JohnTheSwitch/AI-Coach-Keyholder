"""D149 (owner, 2026-12-08: "we should make a way that honesty can go down and up"; he chose verified tasks, honest weeks and owning up).
No network."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from tests.supervision.test_checkins import Env, MON, local
from tests.trust_manager.test_repository import _basic_evidence
from trust_manager.checkin_scoring import HONEST_TASK_WEIGHT, HONEST_WEEK_WEIGHT, OWNED_UP_WEIGHT


def _env(tmp_path) -> Env:
    e = Env(tmp_path)                                             # "d" stands for the honesty domain; "routine" is another one
    e.tm.create_domain(domain_id="routine", display_name="R", description="r", created_via_consent_id="c1", now=local(MON, 9))
    return e


def _handlers(e: Env) -> dict:
    from recovery_plan.repository import RecoveryPlanManager
    from system.penalty_policy import make_penalty_engine
    from system.startup import build_consumer_registry
    registry = build_consumer_registry(e.tm, make_penalty_engine(e.core), RecoveryPlanManager(e.core.db_path, core=e.core), honesty_domain="d")
    return {event_type: reg.handler for event_type, regs in registry._registrations.items() for reg in regs
            if reg.consumer_name == "trust_manager_honesty"}


def _run(e: Env, handler, payload: dict, at) -> None:
    with e.core.transaction() as tx:
        handler(tx, SimpleNamespace(payload=payload, occurred_at=at))


def _score(e: Env) -> float:
    return e.tm.get_domain_state("d").score


def _count(e: Env, kind: str) -> int:
    with e.core.transaction() as tx:
        return tx.fetch_one("SELECT COUNT(*) AS n FROM trust_evidence WHERE evidence_type = ?", (kind,))["n"]


class TestVerifiedTasks:
    def test_a_verified_task_raises_honesty_once(self, tmp_path) -> None:
        e = _env(tmp_path)
        h = _handlers(e)["obedience.task_decided"]
        before = _score(e)
        _run(e, h, {"obedience_task_id": "t1", "status": "passed", "outcome": "verified", "trust_domain": "routine"}, local(MON, 20))
        _run(e, h, {"obedience_task_id": "t1", "status": "passed", "outcome": "verified", "trust_domain": "routine"}, local(MON, 21))
        _run(e, h, {"obedience_task_id": "t2", "status": "failed", "outcome": "rejected"}, local(MON, 21))
        _run(e, h, {"obedience_task_id": "t3", "status": "passed", "outcome": "auto"}, local(MON, 21))   # not verified by others
        assert abs(_score(e) - (before + HONEST_TASK_WEIGHT)) < 1e-9 and _count(e, "honest_task") == 1

    def test_a_verified_sheet_of_lines_counts_but_a_request_does_not(self, tmp_path) -> None:
        e = _env(tmp_path)
        h = _handlers(e)["lines.completed"]
        _run(e, h, {"line_assignment_id": "l1", "verified": True}, local(MON, 20))
        _run(e, h, {"line_assignment_id": "l2", "mode": "request"}, local(MON, 20))
        assert _count(e, "honest_task") == 1


class TestOwningUp:
    def _incident(self, e: Env, at) -> str:
        return e.tm.register_incident_report(rule_group_id="rg", trust_domain="routine", description="x", evidence=_basic_evidence(), now=at).id

    def test_owning_up_earns_a_little_and_a_withdrawal_takes_it_back(self, tmp_path) -> None:
        e = _env(tmp_path)
        h = _handlers(e)
        before = _score(e)
        inc = self._incident(e, local(MON, 10))
        confirmed = {"incident_id": inc, "new_confirmation": "confirmed", "cooperation_self_disclosed": True}
        _run(e, h["incident.confirmation_changed"], confirmed, local(MON, 11))
        _run(e, h["incident.confirmation_changed"], confirmed, local(MON, 12))                  # once per incident
        assert abs(_score(e) - (before + OWNED_UP_WEIGHT)) < 1e-9
        _run(e, h["incident.withdrawn"], {"incident_id": inc}, local(MON, 13))
        _run(e, h["incident.withdrawn"], {"incident_id": inc}, local(MON, 14))
        assert abs(_score(e) - before) < 1e-9

    def test_an_incident_he_did_not_own_up_to_earns_nothing(self, tmp_path) -> None:
        e = _env(tmp_path)
        h = _handlers(e)
        inc = self._incident(e, local(MON, 10))
        _run(e, h["incident.confirmation_changed"], {"incident_id": inc, "new_confirmation": "confirmed", "cooperation_self_disclosed": False},
             local(MON, 11))
        _run(e, h["incident.confirmation_changed"], {"incident_id": inc, "new_confirmation": "provisional", "cooperation_self_disclosed": True},
             local(MON, 11))
        _run(e, h["incident.withdrawn"], {"incident_id": inc}, local(MON, 12))                 # nothing to take back
        assert _count(e, "owned_up") == 0

    def test_owning_up_is_at_most_half_what_the_incident_cost(self, tmp_path) -> None:
        e = _env(tmp_path)
        inc = self._incident(e, local(MON, 10))
        with e.core.transaction() as tx:
            tx.execute("INSERT INTO trust_evidence (id, domain_id, created_at, evidence_type, source_entity_type, source_entity_id, raw_weight, "
                       "evidence_confidence, explanation) VALUES ('ev1', 'routine', ?, 'incident_impact', 'incident', ?, -0.01, 1.0, 'x')",
                       (local(MON, 11).isoformat(), inc))
        _run(e, _handlers(e)["incident.confirmation_changed"], {"incident_id": inc, "new_confirmation": "confirmed", "cooperation_self_disclosed": True},
             local(MON, 11))
        with e.core.transaction() as tx:
            assert tx.fetch_one("SELECT raw_weight FROM trust_evidence WHERE evidence_type = 'owned_up'")["raw_weight"] == 0.005
        assert 0 < HONEST_TASK_WEIGHT < OWNED_UP_WEIGHT < HONEST_WEEK_WEIGHT


class TestHonestWeeks:
    def _day(self, e: Env, at) -> None:
        _run(e, _handlers(e)["daily_evaluation.completed"], {"local_date": at.date().isoformat()}, at)

    def test_seven_days_without_a_honesty_incident_earn_once_per_week(self, tmp_path) -> None:
        e = _env(tmp_path)                                         # the domain began on MON 9:00
        before = _score(e)
        self._day(e, local(MON, 9) + timedelta(days=6, hours=23))
        assert _count(e, "honest_week") == 0
        self._day(e, local(MON, 9) + timedelta(days=7))
        self._day(e, local(MON, 9) + timedelta(days=8))
        assert _count(e, "honest_week") == 1 and abs(_score(e) - (before + HONEST_WEEK_WEIGHT)) < 1e-9
        self._day(e, local(MON, 9) + timedelta(days=14))
        assert _count(e, "honest_week") == 2

    def test_an_incident_restarts_the_week_and_a_withdrawn_one_does_not(self, tmp_path) -> None:
        e = _env(tmp_path)
        inc = e.tm.register_incident_report(rule_group_id="rg", trust_domain="d", description="x", evidence=_basic_evidence(),
                                            now=local(MON, 9) + timedelta(days=3)).id
        self._day(e, local(MON, 9) + timedelta(days=8))
        assert _count(e, "honest_week") == 0
        with e.core.transaction() as tx:
            tx.execute("INSERT INTO incident_withdrawals (incident_id, reason, withdrawn_at) VALUES (?, 'test', ?)",
                       (inc, (local(MON, 9) + timedelta(days=4)).isoformat()))
        self._day(e, local(MON, 9) + timedelta(days=9))
        assert _count(e, "honest_week") == 1

    def test_an_incident_elsewhere_does_not_matter(self, tmp_path) -> None:
        e = _env(tmp_path)
        e.tm.register_incident_report(rule_group_id="rg", trust_domain="routine", description="x", evidence=_basic_evidence(),
                                      now=local(MON, 9) + timedelta(days=3))
        self._day(e, local(MON, 9) + timedelta(days=7))
        assert _count(e, "honest_week") == 1
