"""
system/startup.py

The System Composition Layer's startup orchestrator
(system_state_machine.md Section 7; System State Machine Finding 4:
"startup orchestration was never really [any single module's]
responsibility to begin with"). Owns only sequencing and lifecycle
coordination -- no domain state, no business decisions
(philosophy.md 2.11 applied to orchestration itself, per
system_state_machine.md's own note).

Three domain modules exist today (Trust Manager, Penalty Engine,
Recovery Plan) -- this orchestrator calls only their recovery steps, in
the order system_state_machine.md Section 7 establishes, and skips
steps 3-5 of that section's full sequence (Activity Authorization,
Hygiene Privilege, Goal Management) with no placeholder calls -- those
modules do not exist yet, and adding a commented-out or no-op call for
each would be exactly the kind of speculative scaffolding this
project's own discipline avoids.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from infrastructure.clock import Clock
from infrastructure.consumer_registry import ConsumerRegistry, process_pending_events
from rules_engine.penalty_hold import HANDLERS as PENALTY_HOLD_HANDLERS
from infrastructure.database import Database as CoreDatabase
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.startup_lease import (
    StartupLeaseNotAcquired,
    acquire_system_startup_lease,
    release_system_startup_lease,
)
from goal_management.repository import GoalManager
from penalty_engine.repository import PenaltyEngine
from recovery_plan.models import RecoveryPlanStatus
from recovery_plan.repository import RecoveryPlanManager
from rules_engine.repository import TRIGGER_EVENT_TYPE, RulesEngineService
from trust_manager.models import CooperationAssessment, SeverityTier
from supervision.repository import TRIGGER_EVENT_TYPE as SUPERVISION_TRIGGER
from supervision.repository import SupervisionService
from system.penalty_policy import make_penalty_engine
from trust_manager.repository import TrustManager

logger = logging.getLogger("ai_coach_keyholder.system.startup")

STARTUP_LEASE_DURATION = timedelta(minutes=5)  # parameter, with margin above the expected recovery duration


def _emit_recovery_plan_event(tx, event_type: str, plan, source_event) -> None:
    write_event(
        tx,
        DomainEvent(
            event_type=event_type, source_module="recovery_plan",
            payload={"recovery_plan_id": plan.id, "penalty_window_id": plan.penalty_window_id},
            occurred_at=source_event.occurred_at,
        ),
    )


def build_consumer_registry(
    trust_manager: TrustManager, penalty_engine: PenaltyEngine, recovery_plan: RecoveryPlanManager,
    rules_engine: RulesEngineService | None = None, supervision: SupervisionService | None = None,
    release_engine=None, release_user_id: str | None = None,   # kept for call compatibility; tokens come from the daily pool
    conditioning=None, penalty_notices: dict | None = None, extra_consumers: dict | None = None,
    honesty_domain: str = "honesty",                 # D149: config.honesty_trust_domain; every wearer's default
) -> ConsumerRegistry:
    """
    The real, working cross-module wiring this project's architecture
    has described since domain_events_catalog.md:

    - Penalty Engine reacts to Trust Manager's `incident.confirmation_changed`,
      filtered to `new_confirmation=CONFIRMED` (Finding 1).
    - Recovery Plan reacts to every one of Penalty Engine's own
      `penalty_window.*` lifecycle events (RP-6) -- a second,
      independent instance of the same consumer-handler discipline: every
      handler below reads only its triggering event's own payload and
      never calls another module's public API mid-transaction
      (implementation_conventions.md Section 3; system/README.md). No
      payload extension was needed for Recovery Plan's reactions --
      penalty_window_id/base_duration_hours/new_target_active_hours
      were already present on the existing events.
    """
    registry = ConsumerRegistry()

    def on_incident_confirmation_changed(tx, event) -> None:
        if event.payload.get("new_confirmation") != "confirmed":
            return  # this event fires for every transition, not only reaching CONFIRMED (Finding 1)

        cooperation = CooperationAssessment(
            self_disclosed=event.payload["cooperation_self_disclosed"],
            active_cooperation_in_resolution=event.payload["cooperation_active_cooperation_in_resolution"],
        )
        result = penalty_engine._consume_confirmed_incident_in_transaction(
            tx,
            event.payload["incident_id"],
            event.payload["trust_domain"],
            event.payload["rule_group_id"],
            SeverityTier(event.payload["intrinsic_severity"]),
            cooperation,
            event.occurred_at,
        )
        if result is not None:
            penalty_engine._emit_consumption_events(tx, result, event.occurred_at, rule_group_id=event.payload["rule_group_id"])

    registry.register("incident.confirmation_changed", "penalty_engine", on_incident_confirmation_changed)

    def on_incident_withdrawn(tx, event) -> None:        # owner, 2026-11-29: a withdrawn incident's warning is no prior offense
        penalty_engine._withdraw_warning_in_transaction(tx, incident_id=event.payload["incident_id"], now=event.occurred_at)

    registry.register("incident.withdrawn", "penalty_engine", on_incident_withdrawn)

    # Owner, 2026-11-29 ("Token and incident"): coming while locked costs 1 token when its incident is confirmed; withdrawn = given back.
    def on_caged_orgasm_confirmed(tx, event) -> None:
        from release_engine.caged import RULE_GROUP, caged_cost, charge_in_transaction
        p = event.payload
        if p.get("new_confirmation") == "confirmed" and p.get("rule_group_id") == RULE_GROUP and release_user_id:
            # Owner, 2026-12-01: 2 tokens when a Penalty Window was already running when he owned up.
            from infractions.signals import get_reported_at_in_transaction, get_token_cost_in_transaction
            window = penalty_engine.get_active_or_frozen_penalty_window_in_transaction(tx)
            # D196 (owner, 2026-12-13): a card offered with its own cost (Claude's `caged-offer`) keeps it.
            cost = get_token_cost_in_transaction(tx, p["incident_id"]) or caged_cost(
                window.created_at if window is not None else None, get_reported_at_in_transaction(tx, p["incident_id"]))
            charge_in_transaction(tx, user_id=release_user_id, incident_id=p["incident_id"], now=event.occurred_at, cost=cost)

    def on_caged_orgasm_withdrawn(tx, event) -> None:
        from release_engine.caged import RULE_GROUP, refund_in_transaction
        if event.payload.get("rule_group_id") == RULE_GROUP:
            refund_in_transaction(tx, incident_id=event.payload["incident_id"], now=event.occurred_at)

    registry.register("incident.confirmation_changed", "release_engine", on_caged_orgasm_confirmed)
    registry.register("incident.withdrawn", "release_engine", on_caged_orgasm_withdrawn)

    def on_goal_accountability_assessment_recorded(tx, event) -> None:
        trust_manager._record_goal_assessment_evidence_in_transaction(
            tx,
            assessment_id=event.payload["assessment_id"],
            trust_domain=event.payload["trust_domain"],
            relevant_to_trust=event.payload["relevant_to_trust"],
            direction=event.payload["direction"],
            rationale=event.payload["rationale"],
            now=event.occurred_at,
        )

    registry.register(
        "goal_accountability_assessment.recorded", "trust_manager", on_goal_accountability_assessment_recorded,
    )

    def on_check_in_missed(tx, event) -> None:
        trust_manager._record_check_in_evidence_in_transaction(
            tx, check_in_id=event.payload["check_in_id"], trust_domain=event.payload["trust_domain"],
            kind="missed", now=event.occurred_at, streak=int(event.payload.get("streak", 1)),
        )

    def on_check_in_insufficient(tx, event) -> None:
        trust_manager._record_check_in_evidence_in_transaction(
            tx, check_in_id=event.payload["check_in_id"], trust_domain=event.payload["trust_domain"],
            kind="insufficient", now=event.occurred_at,
        )

    def on_check_in_answered(tx, event) -> None:
        trust_manager._record_check_in_evidence_in_transaction(
            tx, check_in_id=event.payload["check_in_id"], trust_domain=event.payload["trust_domain"],
            # Owner, 2026-12-06: a photo check-in answered in Supervision Mode earns +0.04.
            kind="answered_supervision_photo" if event.payload.get("supervision_photo") is True else "answered", now=event.occurred_at,
        )

    registry.register("check_in.missed", "trust_manager", on_check_in_missed)

    def on_check_in_voided(tx, event) -> None:          # owner, 2026-11-18: a check-in that should never have counted
        trust_manager._void_check_in_evidence_in_transaction(tx, check_in_id=event.payload["check_in_id"], now=event.occurred_at)

    registry.register("check_in.voided", "trust_manager", on_check_in_voided)
    registry.register("check_in.answered", "trust_manager", on_check_in_answered)

    def on_hygiene_on_time(tx, event) -> None:
        trust_manager._record_hygiene_on_time_in_transaction(tx, exemption_id=event.payload["exemption_id"], trust_domain=event.payload["trust_domain"],
                                                             now=event.occurred_at, kind=event.payload.get("kind", "hygiene"),
                                                             double=bool(event.payload.get("double")))

    registry.register("hygiene_opening.relocked_on_time", "trust_manager", on_hygiene_on_time)

    # Owner, 2026-11-30 ("Also harden the misuse by a lot"; "Trust -0.20"): a confirmed hygiene misuse (an overrun, or an opening used for
    # something else) costs -0.20 hygiene Trust in all, -0.12 when he owned up himself.
    def on_hygiene_misuse_confirmed(tx, event) -> None:
        p = event.payload
        if p.get("new_confirmation") != "confirmed" or p.get("rule_group_id") not in ("HYGIENE_MISUSE", "HYGIENE_LATE_SHORT"):
            return
        from infractions.signals import get_admitted_in_transaction, get_overrun_minutes_in_transaction
        admitted = get_admitted_in_transaction(tx, p["incident_id"])
        target = -0.12 if admitted else -0.20
        late = get_overrun_minutes_in_transaction(tx, p["incident_id"])
        if p.get("rule_group_id") == "HYGIENE_LATE_SHORT" or (late is not None and late <= 5):
            target /= 2                       # owner, 2026-11-30: at most 5 minutes late costs half
        trust_manager.record_misuse_cost_in_transaction(tx, incident_id=p["incident_id"], target=target, now=event.occurred_at)

    registry.register("incident.confirmation_changed", "trust_manager_misuse", on_hygiene_misuse_confirmed)

    def on_obedience_task_decided(tx, event) -> None:
        # Owner, 2026-11-17: a task verified in Chaster counts toward ending supervision like an answered check-in.
        p = event.payload
        if p.get("status") == "passed" and p.get("outcome") == "verified" and p.get("trust_domain"):
            trust_manager._record_task_verified_in_transaction(tx, obedience_task_id=p["obedience_task_id"], trust_domain=p["trust_domain"],
                                                               now=event.occurred_at)

    registry.register("obedience.task_decided", "trust_manager", on_obedience_task_decided)

    # D149 (owner, 2026-12-08: "we should make a way that honesty can go down and up"; he chose verified tasks, honest weeks and owning up).
    def on_task_proven(tx, event) -> None:
        p = event.payload
        if p.get("status") == "passed" and p.get("outcome") == "verified" and not p.get("his_word"):      # D162: his word alone proves nothing
            trust_manager._record_honest_task_in_transaction(tx, source_entity_type="obedience_task", source_entity_id=p["obedience_task_id"],
                                                             trust_domain=honesty_domain, now=event.occurred_at)

    def on_lines_proven(tx, event) -> None:
        if event.payload.get("verified") is True:
            trust_manager._record_honest_task_in_transaction(tx, source_entity_type="line_assignment", source_entity_id=event.payload["line_assignment_id"],
                                                             trust_domain=honesty_domain, now=event.occurred_at)

    def on_owned_up(tx, event) -> None:
        p = event.payload
        if p.get("new_confirmation") != "confirmed":
            return
        from infractions.signals import get_admitted_in_transaction
        if p.get("cooperation_self_disclosed") is True or get_admitted_in_transaction(tx, p["incident_id"]):
            trust_manager._record_owned_up_in_transaction(tx, incident_id=p["incident_id"], trust_domain=honesty_domain, now=event.occurred_at)

    def on_owned_up_withdrawn(tx, event) -> None:
        trust_manager._take_back_owned_up_in_transaction(tx, incident_id=event.payload["incident_id"], now=event.occurred_at)

    def on_honest_week(tx, event) -> None:
        trust_manager._record_honest_week_in_transaction(tx, trust_domain=honesty_domain, day=event.payload["local_date"], now=event.occurred_at)

    registry.register("obedience.task_decided", "trust_manager_honesty", on_task_proven)
    registry.register("lines.completed", "trust_manager_honesty", on_lines_proven)
    registry.register("incident.confirmation_changed", "trust_manager_honesty", on_owned_up)
    registry.register("incident.withdrawn", "trust_manager_honesty", on_owned_up_withdrawn)
    registry.register("daily_evaluation.completed", "trust_manager_honesty", on_honest_week)
    registry.register("check_in.insufficient", "trust_manager", on_check_in_insufficient)

    def on_commitment_missed(tx, event) -> None:
        # Phase J3: Trust only. Nothing else consumes this event, by design (test_coach_dm.py).
        trust_manager._record_commitment_evidence_in_transaction(
            tx, commitment_id=event.payload["commitment_id"], trust_domain=event.payload["trust_domain"], now=event.occurred_at,
        )

    registry.register("coach.commitment_missed", "trust_manager", on_commitment_missed)

    def on_commitment_kept(tx, event) -> None:
        # Owner, 2026-11-13: the mirror of on_commitment_missed.
        trust_manager._record_commitment_kept_in_transaction(
            tx, commitment_id=event.payload["commitment_id"], trust_domain=event.payload["trust_domain"], now=event.occurred_at,
        )

    registry.register("coach.commitment_kept", "trust_manager", on_commitment_kept)

    def on_proof_check_passed(tx, event) -> None:
        # Owner, 2026-11-13 (honesty and proof, slice 3): a passed spot check is Honesty evidence.
        trust_manager._record_proof_verified_in_transaction(
            tx, check_id=event.payload["check_id"], trust_domain=event.payload["trust_domain"], now=event.occurred_at,
        )

    registry.register("proof_checks.check_passed", "trust_manager", on_proof_check_passed)

    def on_goal_result_reported(tx, event) -> None:
        # Owner, 2026-11-13: a goal counts through the commitments tied to it.
        from goal_management.repository import record_reported_result_in_transaction
        p = event.payload
        record_reported_result_in_transaction(tx, goal_group_id=p["goal_group_id"], commitment_id=p["commitment_id"], outcome=p["outcome"],
                                              period_start=p["period_start"], period_end=p["period_end"], now=event.occurred_at)

    registry.register("coach.goal_result_reported", "goal_management", on_goal_result_reported)

    if conditioning is not None:
        # Phase F4: a release that Chaster CONFIRMED may raise the hidden Progressive Conditioning factor (token-funded only, consent and owner switch
        # checked inside, once per authorization). Nothing else can raise it.
        def on_release_confirmed(tx, event) -> None:
            conditioning.on_release_confirmed_in_transaction(tx, authorization_id=event.payload["authorization_id"], now=event.occurred_at)

        registry.register("release.provider_confirmed", "progressive_conditioning", on_release_confirmed)

    if supervision is not None:
        # v0.39: a Trust recalculation may start/stop proactive supervision (derived from short-term Trust, owner 2026-11-13).
        registry.register(SUPERVISION_TRIGGER, "supervision", supervision.on_trust_recalculated)
        # The daily evaluation is the clock: evidence ages out of the short-term window without any new event.
        registry.register("daily_evaluation.completed", "supervision", supervision.on_daily_evaluation)

    if rules_engine is not None:
        # Phase 2 (dry run): only RECORDS a trigger here; the evaluation runs
        # after the cascade has settled (RulesEngineService.evaluate_pending).
        registry.register(TRIGGER_EVENT_TYPE, "rules_engine", rules_engine.record_trigger_in_transaction)

    def on_penalty_window_started(tx, event) -> None:
        plan = recovery_plan._create_plan_in_transaction(
            tx, event.payload["penalty_window_id"], event.payload["base_duration_hours"], event.occurred_at,
        )
        _emit_recovery_plan_event(tx, "recovery_plan.created", plan, event)

    def on_penalty_window_frozen(tx, event) -> None:
        plan = recovery_plan._mirror_status_in_transaction(
            tx, event.payload["penalty_window_id"], RecoveryPlanStatus.FROZEN, event.occurred_at,
        )
        if plan is not None:
            _emit_recovery_plan_event(tx, "recovery_plan.frozen", plan, event)

    def on_penalty_window_resumed(tx, event) -> None:
        plan = recovery_plan._mirror_status_in_transaction(
            tx, event.payload["penalty_window_id"], RecoveryPlanStatus.ACTIVE, event.occurred_at,
        )
        if plan is not None:
            _emit_recovery_plan_event(tx, "recovery_plan.resumed", plan, event)

    def on_penalty_window_completed(tx, event) -> None:
        plan = recovery_plan._mirror_status_in_transaction(
            tx, event.payload["penalty_window_id"], RecoveryPlanStatus.COMPLETED, event.occurred_at,
        )
        if plan is not None:
            _emit_recovery_plan_event(tx, "recovery_plan.completed", plan, event)

    def on_penalty_window_target_duration_changed(tx, event) -> None:
        plan = recovery_plan._regenerate_in_transaction(
            tx, event.payload["penalty_window_id"], event.payload["new_target_active_hours"], event.occurred_at,
        )
        if plan is not None:
            write_event(
                tx,
                DomainEvent(
                    event_type="recovery_plan.regenerated", source_module="recovery_plan",
                    payload={
                        "recovery_plan_id": plan.id, "penalty_window_id": event.payload["penalty_window_id"],
                        "new_version": plan.current_version, "new_capacity_hours": plan.recovery_credit_capacity_hours,
                    },
                    occurred_at=event.occurred_at,
                ),
            )

    # The wearer hears about every consequence, queued in the same transaction that consumes the event (system/penalty_notices.py).
    for event_type, handler in (penalty_notices or {}).items():
        registry.register(event_type, "penalty_notices", handler)
    # Owner, 2026-11-14: further consumers by name, e.g. {"lines": {event type: handler}} (lines/service.py).
    for name, handlers in (extra_consumers or {}).items():
        for event_type, handler in handlers.items():
            registry.register(event_type, name, handler)

    # Phase J2: the Rules Engine records the redemption hold and the barrier intents from the window's own events (it evaluates nothing).
    for event_type, handler in PENALTY_HOLD_HANDLERS.items():
        registry.register(event_type, "rules_engine_penalty_hold", handler)

    registry.register("penalty_window.started", "recovery_plan", on_penalty_window_started)
    registry.register("penalty_window.frozen", "recovery_plan", on_penalty_window_frozen)
    registry.register("penalty_window.resumed", "recovery_plan", on_penalty_window_resumed)
    registry.register("penalty_window.completed", "recovery_plan", on_penalty_window_completed)
    registry.register("penalty_window.target_duration_changed", "recovery_plan", on_penalty_window_target_duration_changed)

    def on_recovery_plan_task_completed(tx, event) -> None:
        decision = penalty_engine._record_recovery_credit_in_transaction(
            tx,
            event.payload["recovery_task_completion_id"],
            event.payload["penalty_window_id"],
            event.payload["credit_hours"],
            event.occurred_at,
        )
        penalty_engine._emit_recovery_credit_event(tx, decision, event.occurred_at)

    registry.register("recovery_plan.task_completed", "penalty_engine", on_recovery_plan_task_completed)

    return registry


def on_system_startup(
    core: CoreDatabase, process_id: str, clock: Clock, rules_engine: RulesEngineService | None = None,
    supervision: SupervisionService | None = None, release_task=None, drain_outbox: bool = True,
) -> None:
    """
    THE definitive startup entry point (system_state_machine.md Section
    7), called BEFORE the Discord bot starts / before the first request
    is accepted. Raises StartupLeaseNotAcquired if another instance is
    already performing startup reconciliation -- the caller decides what
    to do about that (wait, or treat it as an accidentally launched
    second instance and exit).
    """
    now = clock.now()
    lease = acquire_system_startup_lease(core, process_id, now, STARTUP_LEASE_DURATION)
    if lease is None:
        raise StartupLeaseNotAcquired("Another instance is already performing startup reconciliation.")

    try:
        trust_manager = TrustManager(core.db_path, core=core)
        penalty_engine = make_penalty_engine(core)
        recovery_plan = RecoveryPlanManager(core.db_path, core=core)
        goal_management = GoalManager(core.db_path, core=core)

        # 1. Trust Manager -- must run first; Penalty Engine's own
        #    consumption flow reads Incident.assessment via
        #    get_incident_assessment(), and must never see an incomplete
        #    result left over from a crash between confirmation and
        #    assessment (trust_manager_technical_design.md 14.3).
        trust_manager.recover_trust_manager_state(now)

        # 2. Penalty Engine -- foundational; any future module that
        #    reads its state (Activity Authorization, Hygiene Privilege)
        #    depends on this running before it, once those modules exist.
        penalty_engine.recover_penalty_window_state(now)

        # 3-4. Activity Authorization, Hygiene Privilege -- not yet
        #      implemented. No placeholder calls; see this module's
        #      docstring.

        # 5. Goal Management -- independent of every other module here
        #    (Section 1: reads nothing from the Trust Manager for its
        #    own decisions), so its position in this sequence relative
        #    to steps 1-2/6 does not matter; placed here to match
        #    system_state_machine.md's own step numbering as closely as
        #    this project's actual module set allows.
        goal_management.recover_goal_management_state(now)

        # 6. Recovery Plan -- a consistency check dependent on (2),
        #    otherwise independent of the not-yet-implemented steps 3-5
        #    (recovery_plan_technical_design.md 8). Detects, does not
        #    silently repair, any ACTIVE/FROZEN window missing its
        #    RecoveryPlan -- the standard at-least-once outbox
        #    redelivery is what actually creates it.
        recovery_plan.recover_recovery_plan_state(now)

        # 7. Outbox publisher -- LAST, so events generated by steps 1-2
        #    above are delivered immediately rather than waiting for the
        #    next cycle.
        registry = build_consumer_registry(
            trust_manager, penalty_engine, recovery_plan, rules_engine, supervision,
            release_engine=None if release_task is None else release_task.engine,
            release_user_id=None if release_task is None else release_task.user_id,
            conditioning=getattr(release_task, "conditioning", None),
        )
        if drain_outbox:
            process_pending_events(core, registry, claimant=process_id, now=now)

        # 8. Rules Engine (Phase 2, DRY RUN, off unless enabled): evaluates the
        #    triggers recorded above. Advisory only -- a failure here must never
        #    abort startup.
        if rules_engine is not None:
            try:
                rules_engine.evaluate_pending(now=now)
            except Exception:
                logger.exception("Rules Engine evaluation failed (dry run; startup continues).")
    finally:
        release_system_startup_lease(core, lease)
