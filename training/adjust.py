"""
training/adjust.py

D180 (live, 2026-12-11): a wearer said their treadmill can't raise its incline and offered a brisk walk; the model agreed, but their plan would have asked for the uphill
walk again the next week. What a machine can't do is read here, and the exercise is worded for what it can. Pure: no database, no model.
"""

from __future__ import annotations

import re
from copy import deepcopy

__all__ = ["without_incline", "flat_walk"]

_NO_INCLINE = (re.compile(r"\b(?:treadmill|machine|it)\b[^.!?]{0,40}\b(?:doesn't|does not|don't|can't|cannot|can not|won't|has no|without|isn't able|not able|no)\b[^.!?]{0,60}\b(?:incline\w*|uphill|hill|slope|elevat\w*)\b"),
               re.compile(r"\b(?:no|without an?|don't have an?|can't (?:set|raise|change|use|adjust) (?:the|an|any)) (?:\w+ )?(?:incline|slope|elevation)\b[^.!?]{0,40}\btreadmill\b"))
_UPHILL = re.compile(r"uphill|incline walk|hill walk", re.IGNORECASE)


def without_incline(text: str) -> bool:
    """"My treadmill doesn't have the option to raise the incline"."""
    said = " ".join((text or "").lower().replace("\u2019", "'").split())
    return "treadmill" in said and any(p.search(said) is not None for p in _NO_INCLINE)


def flat_walk(plan: dict) -> dict | None:
    """The plan (its JSON) with every uphill walk as a brisk walk on the flat; None when it has none. Key, minutes and other names stay."""
    changed = deepcopy(plan)
    hills = [e for e in changed.get("exercises", ()) if _UPHILL.search(str(e.get("name", "")))]
    for e in hills:
        e["name"], e["note"] = "Treadmill, brisk walk", "flat and fast, so you breathe harder but can still talk"
    return changed if hills else None
