"""
infractions/self_report.py

Owner, 2026-11-12 (option A): when the wearer owns up by themselves, it becomes a finding marked as self-disclosed. Live, the wearer wrote that they had
edged during a hygiene opening, and nothing happened.

`is_hygiene_confession` is deterministic, never a model's reading, and deliberately broad: a match only puts a question card under the reply
("Did you just tell me ...?"), and only the wearer's own "Yes" decides anything (`InfractionSignals.offer_self_report`). A false match costs one "No".
English and Czech (diacritics folded).
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text

__all__ = ["is_hygiene_confession", "is_caged_orgasm_confession"]

# The opening: hygiene, the shower, being opened / unlocked for it.
_OPENING = re.compile(
    r"\b(hygien\w*|shower\w*|bath\w*|opening|unlocked|opened|open|sprch\w*|sprs\w*|vana|vane|koupel\w*|odemcen\w*|otevren\w*|otevrel\w*)\b", re.IGNORECASE)
# What it was used for instead.
_ACT = re.compile(
    r"\b(edg(e|ed|es|ing)|cum(med)?|came|orgasm\w*|masturbat\w*|jerk(ed|ing)? (myself )?off|wank\w*|strok(e|ed|ing)( myself| it)?|"
    r"touch(ed|ing)? (myself|my (cock|dick|penis))|play(ed|ing)? with (myself|it)|rubb(ed|ing) (myself|one out)|"
    r"honil|vyhonil|zahonil|udelal jsem se|vystrikl|semenil|hral jsem si|dotykal jsem se)\b", re.IGNORECASE)


# D242 (live, 2026-12-19: a question asking for permission and a plain denial each got the card, five times in twenty minutes): a sentence
# that asks, or that says he did not / will not, owns up to nothing.
_LEAD = r"^(?:(?:but|and|so|well|ok|okay|just|also|then|now)\b[\s,]*)*"
_QUESTION_START = re.compile(_LEAD + r"(?:do|does|did|can|could|may|might|am|is|are|should|shall|will|would|muzu|smim|mohl bych)\b", re.IGNORECASE)
_WH_QUESTION = re.compile(_LEAD + r"(?:how|what|why|when|where|which|who|have|has|was|were)\b.*\?$", re.IGNORECASE)
_DENIAL = re.compile(r"^\s*(?:no|nope|ne)\b|\b(?:i|i've|i'll|i'm)\s+(?:have not|haven't|did not|didn't|do not|don't|will not|won't|am not|"
                     r"was not|wasn't|never)\b|\bnot (?:be )?(?:going to|gonna)\b|\basking\b.*\b(?:if|whether)\b|\bif i (?:have|get|may|can)\b",
                     re.IGNORECASE)


def _owning_sentences(text: str) -> str:
    """The sentences that could own up to something: not a question ("Do I have permission to ...?") and not a denial ("No, I didn't ...")."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    return " ".join(s for s in sentences if _QUESTION_START.search(s) is None and _WH_QUESTION.search(s) is None
                    and _DENIAL.search(s) is None)


def is_hygiene_confession(message: str) -> bool:
    """D242: the act must be told in a sentence that is neither a question nor a denial (the opening may be named anywhere)."""
    if not isinstance(message, str) or not message.strip() or len(message) > 1000:
        return False
    text = plain_text(message).replace("\u2019", "'")
    owned = _owning_sentences(text)
    return _OPENING.search(text) is not None and _ACT.search(owned) is not None


# Owner, 2026-11-29: "I just made myself cum in the cage." Said as something done (first person, past), not a wish or a question.
_CAME = re.compile(
    r"\b(i (just |accidentally )?came(?=\s*($|[.!,]|in\b|inside|while|through|hard|again|without|from|twice|untouched|so\b))|"
    r"i (just |have |had |accidentally )?(cummed|orgasmed|ejaculated|had an orgasm|leaked)|made myself (cum|come|orgasm)|"
    r"(i |i've |i have )(just )?(cum|come) (in|inside|while|through|with)|"
    r"udelal jsem se|vystrikl jsem|mel jsem orgasmus|udelal jsem si to)\b", re.IGNORECASE)


def is_caged_orgasm_confession(message: str) -> bool:
    """Deterministic and broad on purpose: it only puts a card under the reply, and only his "Yes" decides. A question is never one."""
    if not isinstance(message, str) or not message.strip() or len(message) > 1000 or "?" in message:
        return False
    return _CAME.search(plain_text(message)) is not None and not is_hygiene_confession(message)
