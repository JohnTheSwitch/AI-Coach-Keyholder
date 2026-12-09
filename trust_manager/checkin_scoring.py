"""
trust_manager/checkin_scoring.py

Pure scoring for check-in evidence (v0.39). A missed check-in is a clear drop; an
insufficient answer that stayed insufficient after the follow-up window is a minor one.
Values are the owner's matrix; the per-row and per-recalculation caps still bound their effect.
"""

from __future__ import annotations

from trust_manager.models import EvidenceType

__all__ = [
    "CHECKIN_MISSED_WEIGHT", "CHECKIN_MISSED_WEIGHTS", "CHECKIN_INSUFFICIENT_WEIGHT", "CHECKIN_EVIDENCE_CONFIDENCE", "checkin_evidence_spec",
    "COMMITMENT_NOT_KEPT_WEIGHT", "CHECKIN_ANSWERED_WEIGHT", "SUPERVISION_PHOTO_WEIGHT", "TASK_VERIFIED_WEIGHT", "HYGIENE_ON_TIME_WEIGHT", "COMMITMENT_KEPT_WEIGHT", "HONEST_TASK_WEIGHT", "OWNED_UP_WEIGHT", "HONEST_WEEK_WEIGHT", "HONEST_WEEK",
]

# Owner-specified matrix (v0.39 section 11.9): the drop grows with the number of CONSECUTIVE missed check-ins.
CHECKIN_MISSED_WEIGHTS = {1: -0.02, 2: -0.04, 3: -0.06}      # the 3rd and every later consecutive miss use -0.06
CHECKIN_MISSED_WEIGHT = CHECKIN_MISSED_WEIGHTS[1]

# Owner, 2026-11-13: a check-in answered on time and well enough earns as much as a first miss costs. Before, only a whole clean day earned anything
# (+0.008 at first), so from 0.00 leaving Supervision Mode took about 24 perfect days in a row.
CHECKIN_ANSWERED_WEIGHT = 0.02
# Owner, 2026-12-06 ("1 photo a day" in Supervision Mode instead of text check-ins): "An answered photo counts +0.04, because a picture proves
# more than a text reply."
SUPERVISION_PHOTO_WEIGHT = 0.04

# Owner, 2026-11-13: hygiene Trust had no way up at all. A planned opening relocked on time earns the same.
# Owner, 2026-11-30 ("This is so slow. It should be quicker"; "+0.04 per clean one"): twice that.
HYGIENE_ON_TIME_WEIGHT = 0.04
# Owner, 2026-11-30 ("with lower number of hygiene openings it's harder to get the trust up"; "Bigger step on lower tiers"): the step follows the
# break tier (infractions.hygiene.policy_for: below 0.45 = 3 a week, below 0.70 = 5, below 0.85 = 6, else 7).
HYGIENE_TIER_STEPS = ((0.45, 0.06), (0.70, 0.04), (0.85, 0.035))
HYGIENE_TOP_STEP = 0.03


def hygiene_on_time_weight(score: float | None) -> float:
    if score is None:
        return HYGIENE_ON_TIME_WEIGHT
    for threshold, step in HYGIENE_TIER_STEPS:
        if score < threshold:
            return step
    return HYGIENE_TOP_STEP

# Owner, 2026-11-17 ("should tasks and workouts verified in Chaster count toward ending supervision, the same as an answered check-in?
# - yes"): a daily obedience task, a training session or a board task verified by the Chaster community earns as much as an answered
# check-in, in the check-in domain. Never backfilled (he answered plain "yes"), never for a task credited by the owner's own word.
TASK_VERIFIED_WEIGHT = CHECKIN_ANSWERED_WEIGHT

# An answer that stayed insufficient after the follow-up window.
CHECKIN_INSUFFICIENT_WEIGHT = -0.01

# BOOTSTRAP_DEFAULT(owner=undecided, mechanism=code):
# System-observed facts (a deadline passed) carry full confidence.
CHECKIN_EVIDENCE_CONFIDENCE = 1.0

# Phase J3 (owner, 2026-11-04): a commitment reported as not kept is a minor Trust reduction and nothing else. Half a first missed check-in, and flat: no streak.
COMMITMENT_NOT_KEPT_WEIGHT = -0.01

# Owner, 2026-11-13: a commitment reported as kept earns as much as not keeping it costs (before, commitments could only lower Trust).
COMMITMENT_KEPT_WEIGHT = 0.01
PROOF_VERIFIED_WEIGHT = 0.01                     # owner, 2026-11-13: "a passed check (+0.01)" in the Honesty domain
# D149 (owner, 2026-12-08, "a way that honesty can go down and up"): what raises Honesty besides a passed spot check.
HONEST_TASK_WEIGHT = 0.005                       # a task or a sheet of lines verified by the Chaster community
OWNED_UP_WEIGHT = 0.01                           # owning up: always less than what the incident itself costs
HONEST_WEEK_WEIGHT = 0.02                        # seven days in a row with no Honesty incident
HONEST_WEEK = 7                                  # days


def checkin_evidence_spec(kind: str, streak: int = 1) -> tuple[EvidenceType, float, float]:
    """(evidence type, raw weight, confidence) for 'missed' (with its position `streak` in a run of consecutive
    misses) or 'insufficient'."""
    if kind == "missed":
        if isinstance(streak, bool) or not isinstance(streak, int) or streak < 1:
            raise ValueError("streak must be a positive int")
        return EvidenceType.CHECKIN_MISSED, CHECKIN_MISSED_WEIGHTS[min(streak, 3)], CHECKIN_EVIDENCE_CONFIDENCE
    if kind == "insufficient":
        return EvidenceType.CHECKIN_INSUFFICIENT, CHECKIN_INSUFFICIENT_WEIGHT, CHECKIN_EVIDENCE_CONFIDENCE
    if kind == "answered":
        return EvidenceType.CHECKIN_ANSWERED, CHECKIN_ANSWERED_WEIGHT, CHECKIN_EVIDENCE_CONFIDENCE
    if kind == "answered_supervision_photo":
        return EvidenceType.CHECKIN_ANSWERED, SUPERVISION_PHOTO_WEIGHT, CHECKIN_EVIDENCE_CONFIDENCE
    raise ValueError(f"unknown check-in evidence kind: {kind!r}")
