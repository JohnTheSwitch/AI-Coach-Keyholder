"""Owner, 2026-11-29 ("Yes, undo it"): a confirmed incident can be withdrawn. Its Trust weight comes back, it no longer counts as a confirmed
incident, its warning is no prior offense and its lines are dropped (a sheet on Chaster is taken back)."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from penalty_engine.repository import PenaltyEngine
from tests.lines.test_lines import NOW, assign, rows
from tests.penalty_engine.test_repository import FIXED_TIME, _confirm_incident
from trust_manager.repository import TrustManager


def _world(tmp_path):
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    tm = TrustManager("unused", core=core)
    tm.create_domain(domain_id="chastity", display_name="Chastity", description="...", created_via_consent_id="c", now=FIXED_TIME)
    return core, tm


def test_withdrawing_gives_the_trust_back_and_stops_it_counting(tmp_path) -> None:
    core, tm = _world(tmp_path)
    incident = _confirm_incident(tm)
    before = tm.get_domain_state("chastity").score
    assert [c.id for c in tm.get_confirmed_incidents_since(FIXED_TIME - timedelta(days=1))] == [incident.id]
    assert tm.withdraw_incident(incident.id, reason="his date", now=FIXED_TIME + timedelta(hours=1))
    assert tm.get_confirmed_incidents_since(FIXED_TIME - timedelta(days=1)) == []
    pieces = rows(core, "SELECT source_entity_type, raw_weight FROM trust_evidence WHERE source_entity_id = ? ORDER BY created_at", incident.id)
    assert [p["source_entity_type"] for p in pieces] == ["incident", "manual_review"]
    assert float(pieces[0]["raw_weight"]) == -float(pieces[1]["raw_weight"])
    assert tm.get_domain_state("chastity").score >= before
    assert rows(core, "SELECT payload_json FROM domain_events WHERE event_type = 'incident.withdrawn'")
    assert not tm.withdraw_incident(incident.id, reason="again", now=FIXED_TIME + timedelta(hours=2))     # once
    assert not tm.withdraw_incident("no-such", reason="x", now=FIXED_TIME)


def test_a_withdrawn_warning_is_no_prior_offense(tmp_path) -> None:
    core, _tm = _world(tmp_path)
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO incident_warnings (incident_id, trust_domain, rule_group_id, consumed_at) VALUES ('i1', 'chastity', 'rg', ?)",
                     (FIXED_TIME.isoformat(),))
        conn.commit()
    pe = PenaltyEngine("unused", core=core)
    with core.transaction() as tx:
        assert pe._withdraw_warning_in_transaction(tx, incident_id="i1", now=FIXED_TIME)
        assert not pe._withdraw_warning_in_transaction(tx, incident_id="i1", now=FIXED_TIME)
    assert rows(core, "SELECT withdrawn_at FROM incident_warnings")[0]["withdrawn_at"] is not None


def test_lines_are_dropped_and_a_sheet_on_chaster_comes_back(tmp_path) -> None:
    from lines.service import LineService
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    lines = LineService(core, user_id="wearer")
    assign(lines, core, "penalty_warning.recorded", incident="inc-1")
    with core.raw_connection() as conn:
        conn.execute("UPDATE line_assignments SET lock_id = 'lock', task_id = 'task-1'")
        conn.commit()
    with core.transaction() as tx:
        lines.consumers()["incident.withdrawn"](tx, SimpleNamespace(event_type="incident.withdrawn", payload={"incident_id": "inc-1"},
                                                                   occurred_at=NOW))
    assert lines.open_lines("wearer") == 0
    row = rows(core, "SELECT status, withdrawn_at FROM line_assignments")[0]
    assert row["status"] == "done" and row["withdrawn_at"] is not None
    unassigned = []
    chaster = SimpleNamespace(current_task=lambda lock: {"id": "task-1"}, unassign=lambda lock: unassigned.append(lock))
    lines.paper = SimpleNamespace(chaster=chaster, halted=lambda: False, lock_id=lambda now: "lock", slot_taken=lambda: False)
    lines.paper_tick(NOW)
    assert unassigned == ["lock"] and rows(core, "SELECT task_id FROM line_assignments")[0]["task_id"] is None
    lines.paper_tick(NOW)
    assert unassigned == ["lock"]                                               # once


def test_the_conversation_is_told_a_withdrawn_incident_no_longer_counts(tmp_path) -> None:
    """Live, 2026-11-29: after the withdrawal the model was still told the incident 'counted'."""
    from datetime import timezone
    from infractions.signals import get_recent_questions
    core, tm = _world(tmp_path)
    incident = _confirm_incident(tm)
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO infraction_signals (id, user_id, kind, subject_id, trust_domain, detail, status, created_at, review_after, "
                     "incident_id, decided_at) VALUES ('s1', 'u', 'obedience_missed', 'x', 'chastity', 'Task failed.', 'confirmed', ?, ?, ?, ?)",
                     (FIXED_TIME.isoformat(), FIXED_TIME.isoformat(), incident.id, FIXED_TIME.isoformat()))
        conn.commit()
    local = lambda t: t.astimezone(timezone.utc)
    assert get_recent_questions(core, "u", FIXED_TIME, local=local)[0]["stage"] == "counted"
    tm.withdraw_incident(incident.id, reason="test", now=FIXED_TIME)
    assert get_recent_questions(core, "u", FIXED_TIME, local=local)[0]["stage"] == "withdrawn"


def test_no_lines_for_an_incident_withdrawn_before_its_warning_was_consumed(tmp_path) -> None:
    """Live, 2026-12-02 06:25: incident.withdrawn was consumed before penalty_warning.recorded, and 20 lines were assigned for nothing."""
    from lines.service import LineService
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    lines = LineService(core, user_id="wearer")
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO incident_withdrawals (incident_id, reason, withdrawn_at) VALUES ('inc-1', 'r', '2026-12-02T05:25:54Z')")
        conn.commit()
    assign(lines, core, "penalty_warning.recorded", incident="inc-1")
    assert rows(core, "SELECT * FROM line_assignments") == [] and lines.open_lines("wearer") == 0


def test_claude_can_drop_lines_of_a_withdrawn_incident_only(tmp_path) -> None:
    """Live, 2026-12-02: `lines-drop-withdrawn` for the 20 lines assigned after their incident was withdrawn."""
    from lines.service import LineService
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    lines = LineService(core, user_id="wearer")
    assign(lines, core, "penalty_warning.recorded", incident="inc-1")
    line_id = rows(core, "SELECT id FROM line_assignments")[0]["id"]
    assert lines.drop_withdrawn(line_id, now=NOW) is False                    # the incident still counts
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO incident_withdrawals (incident_id, reason, withdrawn_at) VALUES ('inc-1', 'r', '2026-12-02T05:25:54Z')")
        conn.commit()
    assert lines.drop_withdrawn(line_id, now=NOW) is True and lines.open_lines("wearer") == 0
    assert lines.drop_withdrawn(line_id, now=NOW) is False
