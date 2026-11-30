"""
penalty_engine/violations_catalog.py

The rule-violation catalog by domain (v0.39, section 11.8). Declarative data only: no I/O, not wired yet. It records the
owner-specified severity, the Trust drop of a first/warning offense, and side effects. Whether a code can be detected
automatically depends on modules that may not exist yet; those entries are marked `detectable=False`. `infractions/` detects HYGIENE_MISUSE and EPISTEMIC_MISREPRESENTATION.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from penalty_engine.duration import ViolationSeverity as S

__all__ = ["Violation", "CATALOG", "DEFAULT_TRUST_DROP", "get", "by_domain"]

# Owner default for a violation that has no specific drop of its own.
DEFAULT_TRUST_DROP = {S.MINOR: Decimal("0.02"), S.MODERATE: Decimal("0.05"), S.SEVERE: Decimal("0.10")}


@dataclass(frozen=True)
class Violation:
    code: str
    domain: str                       # hygiene | supervision | integrity
    severity: S
    trust_drop: Decimal               # applied to the Trust score on a first / warning occurrence
    description: str
    side_effects: tuple[str, ...] = ()
    detectable: bool = True           # False while the detecting module does not exist


def _v(code, domain, severity, drop, description, side=(), detectable=True) -> Violation:
    """`drop=None` means the owner gave no specific number: the severity default applies."""
    return Violation(code, domain, severity, DEFAULT_TRUST_DROP[severity] if drop is None else Decimal(drop),
                     description, tuple(side), detectable)


CATALOG: tuple[Violation, ...] = (
    # Owner decision (2026-11-03, Phase J2, philosophy 3.8 / 3.9): the only hygiene infraction is misuse of a DISCRETIONARY break.
    # Mandatory Hygiene/Health Access and the Emergency Override never create an Incident or a penalty, and have no entry here.
    _v("HYGIENE_MISUSE", "hygiene", S.SEVERE, None, "Discretionary hygiene break used for an unauthorized purpose, or past its allowed length or number"),
    _v("CHECKIN_MISSED_FIRST", "supervision", S.MINOR, "0.02", "First missed check-in (warning)"),
    _v("CHECKIN_INSUFFICIENT", "supervision", S.MINOR, "0.01", "Insufficient check-in response after the grace window"),
    _v("CHECKIN_REPEATED_NONCOMPLIANCE", "supervision", S.MINOR, "0.06",
       "Three consecutive missed check-ins, or three within 48 hours"),
    _v("DETECTION_UNANSWERED", "supervision", S.MINOR, "0.02", "A detector's question went unanswered past its deadline (warning only)"),
    _v("EXEMPTION_OVERRIDE", "supervision", S.MINOR, "0.03", "Took a declined exemption anyway, disclosed by the wearer (warning only)"),
    _v("FALSE_REPORT", "integrity", S.MINOR, "0.03", "A spot check of a Done report was missed or its photo rejected, and not explained (warning only)"),
    _v("RELEASE_WINDOW_OVERRUN", "hygiene", S.MINOR, "0.03", "No verification picture within the 2-hour window after a release, and not explained (warning only)"),
    _v("HYGIENE_PICTURE_MISSING", "hygiene", S.MINOR, "0.03", "No verification picture within 30 minutes of relocking after a planned hygiene opening, and not explained (warning only)"),
    _v("HYGIENE_LATE_SHORT", "hygiene", S.MINOR, "0.03", "A planned hygiene opening relocked at most 5 minutes late (owner, 2026-11-30: half the Trust cost, warning only)"),
    _v("CAGED_ORGASM", "integrity", S.MINOR, "0.03", "Came while locked, without a release (owner, 2026-11-29: also costs a token)"),
    _v("OBEDIENCE_TASK_MISSED", "supervision", S.MINOR, "0.03", "The daily obedience task was not done in time or its photo was rejected, and not explained (warning only)"),
    _v("SUPERVISION_ABANDONED", "supervision", S.SEVERE, None, "No communication for more than 24 hours",
       ("high_security_status",), detectable=False),
    _v("STATUS_REPORT_LATE", "integrity", S.MINOR, "0.02", "Late status report in the app", detectable=False),
    _v("CHASTER_SETTINGS_TAMPERED", "integrity", S.MODERATE, None, "Unauthorized change of Chaster settings or extensions",
       detectable=False),
    _v("LOCK_RENEWAL_DELAYED", "integrity", S.MODERATE, None, "Delayed lock renewal after session completion", detectable=False),
    _v("EPISTEMIC_MISREPRESENTATION", "integrity", S.SEVERE, None,
       "Claimed locked while the provider reports unlocked"),
    # G5 (owner, 2026-11-15; philosophy v1.17): a health or emergency claim that stored facts put in doubt, judged on the wearer's explanation
    # and confirmed as not a genuine health or safety need. A full Incident (it may open or extend a Penalty Window). A genuine need never is.
    # Owner, 2026-11-16 (the tamper watch): the bot's code or stored history changed outside the bot, and not explained. A full Incident in the
    # Honesty domain, moderate like a tampered Chaster setting; an explanation ("I fixed X myself") clears it.
    _v("SYSTEM_TAMPERING", "integrity", S.MODERATE, None,
       "The bot's code or stored history was changed outside the bot (a commit not by Claude, a dirty start, an edited database), and not explained"),
    _v("FALSE_HEALTH_CLAIM", "integrity", S.SEVERE, None,
       "A health opening, health exemption or emergency unlock confirmed by the judge as not a genuine health or safety need"),
)

_BY_CODE = {v.code: v for v in CATALOG}


def get(code: str) -> Violation:
    return _BY_CODE[code]


def by_domain(domain: str) -> tuple[Violation, ...]:
    return tuple(v for v in CATALOG if v.domain == domain)
