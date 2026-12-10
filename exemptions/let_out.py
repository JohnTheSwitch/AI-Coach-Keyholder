"""
exemptions/let_out.py

D159 (owner, 2026-12-10: "make sure that everything runs smoothly for him"): another wearer asks to be let out in their own words. The strict
matchers of `service.py` know "hygiene opening", "exemption" and "partner release"; "can you unlock me to clean?" went to the model, which can
open nothing. `let_out_request` reads such a message deterministically and only ever offers a card or the list of ways; the buttons commit.

Wired for other wearers only (system/tenant_factory.py); the owner's own matching is unchanged.
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text

__all__ = ["let_out_request", "HYGIENE", "PARTNER", "EXEMPTION", "WAYS"]

HYGIENE, PARTNER, EXEMPTION, WAYS = "hygiene", "partner", "exemption", "ways"

_DEVICE = r"(it|this|that|(the|my) (cage|device|belt|lock|chastity\w*))"
_LET_OUT = re.compile(r"\b((unlock|open|release|free) me|let me (out|off|free)|(get|be) (unlocked|released|freed|let out)|get (me )?out(?! of (?!"
                      + _DEVICE + r"|chastity))|be out(?! of (?!" + _DEVICE + r"|chastity))|"
                      r"need out|want out|wants? me (unlocked|out|free|released)|(take|get|have) " + _DEVICE + r" off|(open|unlock) (my|the) (lock|cage|device|belt)|"
                      r"i unlock|release (with|for)|remove (my|the) (cage|device|belt))\b")
_ASKS = re.compile(r"\b(can|could|may|please|pls|i need|need to (?:be|get) (?:out|unlocked|free)|i want|i'd like|i would like|let me|would you|will you|i have to|i must|i gotta|wants? me|"
                   r"am i allowed|is it ok\w*)\b")
_SHORT = re.compile(r"^(unlock|release)( (me|with|for|to)( .*)?)?$|^(hygiene|shower|cleaning)( please)?$")       # "unlock for my wife", "hygiene"
_NOT_A_REQUEST = re.compile(r"\b(when|what time|how long|how many|how much|why|can't wait|cannot wait|don't|do not|never|won't|wouldn't|if you (ever )?|"
                            r"dream\w*|imagin\w*|fantas\w*)\b")
_HOW = re.compile(r"\b(how (do|can|could|would) i (get|be) (out|unlocked|released|let out|freed)|ways? (to get )?out|what are my options)\b")
_CLEAN = re.compile(r"\b(clean\w*|wash\w*|shower\w*|bath\w*|hygiene|shav\w*|rins\w*)\b")
_CLEAN_SELF = re.compile(r"\b((clean|wash|rinse|shave) (up|myself|down there|under\w*|" + _DEVICE + r")|(cleaning|shower|wash) (break|opening|time))\b")
_WITH_PARTNER = re.compile(r"\b(wife|husband|spouse|partner|girlfriend|boyfriend|fiancee?|gf|bf|sex|intima\w*|make love|date night)\b")
_HEALTH = re.compile(r"\b(doctor\w*|medical|hospital|scan|mri|x-?ray|surgery|physio\w*|hurt\w*|pain\w*|sore\w*|swollen|swell\w*|numb\w*|bleed\w*|blood|"
                     r"infect\w*|injur\w*|rash|emergency|appointment)\b")
# D166: time with a partner comes with little warning, so plain words for it show the card too; it opens nothing by itself.
_WHO = r"(?:my )?(?:wife|husband|spouse|partner|girlfriend|boyfriend|fiancee?|gf|bf)"
_PARTNER_TIME = re.compile(rf"^(?:please |sir |ok |okay )*(?:open|unlock|release|free)(?: me| up| my (?:cage|lock|device))?(?: up)?(?: please)?(?: now)? for {_WHO}\b|"
                           r"\b(?:my|the|this|a|our)(?: free)? (?:weekend|partner|weekly) release\b|\bmy free release\b|^(?:free |weekend )+release\b|"
                           rf"\b{_WHO} (?:is|'s) (?:in the mood|ready for (?:me|sex))\b|\b{_WHO} (?:really )?(?:wants?|needs?|asked for) (?:(?:to have )?sex|me (?:out|unlocked|uncaged|free))\b|"
                           rf"\b(?:we|i|{_WHO} and i)(?:'re|'m| are| am) (?:about to|going to|gonna|ready to) (?:have sex|make love)\b")
_NOT_NOW = re.compile(r"\b(might|maybe|perhaps|had|last|yesterday|never|if|used|when|how|what|why|didn't|doesn't|don't|won't|not)\b")
_A_WHILE = re.compile(r"\bfor (a |an |the )?(little |short )?(while|bit|moment|minute\w*|sec\w*|hour\w*|day|night|evening|now|today|tonight|me|good)\b")
_EVENT = re.compile(r"\b(for|because|since|so (that )?i|to (go|travel|fly|play|swim|see|visit|do|work)|tomorrow|airport|flight|wedding|party|gym|swim\w*|sports?|event|"
                    r"meeting|trip|work|school|class)\b")


def let_out_request(message: str) -> str | None:
    """HYGIENE, PARTNER or EXEMPTION (the card to offer), WAYS (they ask to be let out and give no reason, or ask how), or None."""
    if not isinstance(message, str) or len(message) > 300:
        return None
    text = plain_text(message)
    if _HOW.search(text) is not None:
        return WAYS
    if _PARTNER_TIME.search(text) is not None and _NOT_NOW.search(text) is None:
        return PARTNER
    short = _SHORT.match(text.strip(" .!?")) is not None
    if _NOT_A_REQUEST.search(text) is not None or (_ASKS.search(text) is None and not short):
        return None
    if _LET_OUT.search(text) is None and not (short and _CLEAN.search(text) is None):
        return HYGIENE if short or _CLEAN_SELF.search(text) is not None else None
    if _HEALTH.search(text) is not None:
        return EXEMPTION
    if _CLEAN.search(text) is not None:
        return HYGIENE
    if _WITH_PARTNER.search(text) is not None:
        return PARTNER
    return EXEMPTION if _EVENT.search(_A_WHILE.sub(" ", text)) is not None else WAYS
