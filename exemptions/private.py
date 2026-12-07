"""
exemptions/private.py

D133 (owner, 2026-12-06: "people could see or feel it" should be approved by code). The device stays private: when the reason for an exemption
says other people could see or feel it there (tight clothes, close contact such as a partner dance), code approves it, never a model. Live the
same day, a dance class was declined as "plans" although the clothes would show it.

Deterministic, on the wearer's own words. A negation just before the phrase ("nobody would see it") does not count.
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text

__all__ = ["is_seen_by_others", "PRIVATE_AUTO_HOURS", "PRIVATE_PER_WEEK"]

PRIVATE_AUTO_HOURS = 24          # like health: code approves at most a day; a longer request is cut to this, and he can ask again
PRIVATE_PER_WEEK = 2             # D140 (owner, 2026-12-07, "2 a week by code"): in any 7 days; more go to the judge

_WHO = r"(people|someone|somebody|anyone|anybody|others|other people|everyone|everybody|they|classmates|my (dance )?partner|my partners|the girls?|the boys?|she|he)"
_SEEN = re.compile(
    r"\b("
    rf"{_WHO} (could|can|would|might|will|may) (see|notice|feel|spot|tell)"
    rf"|(could|can|would|might|will|may) {_WHO} (see|notice|feel|spot|tell)"
    r"|(could|can|would|might|will|may) (see|notice|feel|spot) (it|the cage|my cage|the device|that)"
    r"|(could|would|might|will|may) be (seen|noticed|felt|spotted|visible)"
    r"|(it|the cage|my cage|the device)('s| is| would be| will be| might be| could be) (visible|noticeable|showing)"
    r"|show(s|ing)? (through|under)|bulg\w*|see-through"
    r"|(bylo by|by bylo|bude|je) (to )?videt|by (to )?(nekdo )?(videl|videli|poznal|poznali|citil|citili|nahmatal)"
    r")\b")
_NEGATION = re.compile(r"\b(nobody|no one|noone|not|never|nothing|n't|nikdo|nebude|neni|nebylo)\b[^.!?\n]{0,20}$")


def is_seen_by_others(text: str | None) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    folded = plain_text(text).replace("n't", " n't")
    for match in _SEEN.finditer(folded):
        if _NEGATION.search(folded[max(0, match.start() - 30):match.start()]) is None:
            return True
    return False
