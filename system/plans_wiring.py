"""
system/plans_wiring.py

Owner, 2026-11-29: "the system shouldn't clash with social and especially romantic life ... so able to postpone". Wires "I have plans"
(obedience/service.py) into a wearer's runtime: the offer in the chat, the paused day in the daily evaluation and the line in the weekly
review. His answers: streak kept, no token; no limit, the weekly review shows each use; and yesterday's incident undone (`correct_28_nov`).
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from infrastructure.decision_log import decision

logger = logging.getLogger("ai_coach_keyholder.system.plans")

__all__ = ["wire_plans", "correct_28_nov"]

INCIDENT_28_NOV = "04d93457-eea1-4e23-8e1d-d7af6aaa9823"
REASON_28_NOV = "he told the bot about his date before the deadline (owner, 2026-11-29)"


def wire_plans(obedience, core, application_service, daily, weekly_review=None) -> None:
    from obedience.service import get_plans_days, is_plans_mention
    user = obedience.user_id
    application_service.plans_offer = (lambda user_id, text, now, o=obedience:
                                       o.plans_offer(user_id, now) if is_plans_mention(text) else None)
    application_service.alone_answer = lambda user_id, text, now, o=obedience: o.alone_answer(user_id, text, now)    # D216
    if daily is not None:
        daily.plans_on = lambda day, c=core, u=user: bool(get_plans_days(c, u, day.isoformat(), day.isoformat()))
        obedience.day_spoiled = lambda day, d=daily: d.is_spoiled(day)      # D268: no paused-day promise the evening cannot keep
    if weekly_review is not None:
        wire_weekly(weekly_review, core, user)


def wire_weekly(weekly_review, core, user: str) -> None:
    from obedience.service import get_plans_days
    weekly_review.plans_between = lambda start, end, c=core, u=user: get_plans_days(c, u, start.isoformat(), end.isoformat())
    from datetime import timedelta
    from exemptions.service import get_partner_releases
    weekly_review.partner_between = (lambda start, end, c=core, u=user:
                                     get_partner_releases(c, u, start.isoformat(), (end + timedelta(days=1)).isoformat()))
    # Owner, 2026-11-30: the audit log (owner commands, bot downtime) in the review. UTC dates are close enough for a weekly list.
    from audit_log.service import get_downtime, get_operator_actions
    weekly_review.operator_between = lambda start, end, c=core: get_operator_actions(c, start.isoformat(), (end + timedelta(days=1)).isoformat())
    weekly_review.downtime_between = lambda start, end, c=core: get_downtime(c, start.isoformat(), (end + timedelta(days=1)).isoformat())
    # D115 (owner, 2026-12-05, "Both"): training and sleep as charts in the review.
    from health_data.service import get_sleep_nights
    from obedience.service import get_training_outcomes
    from training.service import get_top_weights
    weekly_review.training_between = lambda start, end, c=core, u=user: get_training_outcomes(c, u, start.isoformat(), end.isoformat())
    weekly_review.lifts_between = lambda start, end, c=core, u=user: get_top_weights(c, u, start.isoformat(), end.isoformat())
    weekly_review.sleep_between = lambda start, end, c=core, u=user: get_sleep_nights(c, u, start.isoformat(), end.isoformat())


def correct_28_nov(obedience, trust, daily, *, now: datetime) -> None:
    """Idempotent: each step changes nothing the second time."""
    if obedience.correct_to_plans("2026-11-28", reason=REASON_28_NOV, now=now):
        logger.info("28 Nov: the missed task was corrected to 'I have plans'.")
    if trust.withdraw_incident(INCIDENT_28_NOV, reason=REASON_28_NOV, now=now):
        decision("trust_manager", "An incident was withdrawn (28 Nov, his date).", incident_id=INCIDENT_28_NOV)
    if daily is not None:
        daily.correct_as_paused([date(2026, 11, 28)], reason=REASON_28_NOV, now=now)
