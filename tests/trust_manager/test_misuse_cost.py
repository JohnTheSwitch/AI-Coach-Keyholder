"""Owner, 2026-11-30 ("Also harden the misuse by a lot"; "Trust -0.20"): a confirmed hygiene misuse costs -0.20 hygiene Trust in all
(-0.12 owned up), and a withdrawal gives it all back."""

from __future__ import annotations

from datetime import timedelta

from tests.lines.test_lines import rows
from tests.penalty_engine.test_repository import FIXED_TIME, _confirm_incident
from tests.trust_manager.test_incident_withdrawal import _world


def _effect(core, incident_id) -> float:
    pieces = rows(core, "SELECT raw_weight, evidence_confidence FROM trust_evidence WHERE source_entity_id = ?", incident_id)
    return sum(float(p["raw_weight"]) * float(p["evidence_confidence"]) for p in pieces)


def test_the_cost_tops_up_to_the_target_and_comes_back_on_withdrawal(tmp_path) -> None:
    core, tm = _world(tmp_path)
    incident = _confirm_incident(tm)
    before = tm.get_domain_state("chastity").score
    with core.transaction() as tx:
        assert tm.record_misuse_cost_in_transaction(tx, incident_id=incident.id, target=-0.20, now=FIXED_TIME)
        assert not tm.record_misuse_cost_in_transaction(tx, incident_id=incident.id, target=-0.20, now=FIXED_TIME)    # once
    assert abs(_effect(core, incident.id) - (-0.20)) < 1e-6
    assert tm.get_domain_state("chastity").score < before
    assert tm.withdraw_incident(incident.id, reason="test", now=FIXED_TIME + timedelta(hours=1))
    assert abs(_effect(core, incident.id)) < 1e-6
