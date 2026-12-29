"""
conversation_engine/voice.py

D190 (owner, 2026-12-12: "even the automised messages (check-ins, obedience tasks, penalty windows...) should have a touch from the bot"). The keyholder puts a
message that code wrote into her own words, through the conversation model and its persona (ApplicationService.in_her_words). Code keeps the facts: a rewrite is
used only when every time, number, **bold** part, `command`, quote and link of the original is still in it, it adds no number of its own, it keeps every "no",
"not" and "never", and its length stays close to the original's. Anything else, or any failure, sends the original. Pure: no model here.
"""

from __future__ import annotations

import re

__all__ = ["NOTICE_NOTE", "QUESTION_NOTE", "VOICED_KINDS", "adds_a_remark", "fits_notice", "keeps_the_facts", "keeps_the_question", "voiceable", "MAX_VOICED"]

# Routine notices to the wearer. Not: consent and set-up texts, plans and lists, the owner's own admin notices, Claude's notes, quotes of what they wrote.
VOICED_KINDS = frozenset({
    "obedience_task", "lines", "check_in", "task_board", "penalty_window", "penalty_warning", "sleep_photo", "temptation", "protocol", "milestone",
    "training", "exemption_overdue", "recovery_task", "supervision", "health_pattern", "duolingo", "release_token_forecast", "release",
    "infraction_wearer", "reminder",
})
MAX_VOICED = 700            # longer texts (plans, lists, reviews) go as they are

NOTICE_NOTE = ("The app is about to send the user the message below, from you. Say it in your own voice instead, the way you would text it to them: natural and "
               "personal, in your usual tone with them, not like a form. You may add a few words of your own (a tease, praise, a firm word, a nod to something they "
               "told you) as long as no fact changes. Keep every fact exactly as it is: every time, date, number, name, **bold** part, `command` and quote must "
               "appear unchanged, and keep every 'no', 'not' and 'never'. Add nothing: no new task, number, time, promise, threat or question, and no greeting if it "
               "has none. Don't mention an app, a system or a notice. Reply with the message only.")
QUESTION_NOTE = ("It is time for one of the user's check-ins: you ask them the question below. Ask it in your own words, the way you would text it to them, and "
                 "you may tie it to one thing they told you today. One or two sentences; it must still ask for everything the question asks. No task, no deadline, "
                 "no photo, nothing about the release. Reply with the question only.")

_TIME = re.compile(r"\b\d{1,2}:\d{2}\b")
_NUMBER = re.compile(r"(?<![\w.])[+-]?\d+(?:[.,]\d+)?(?![\w])")
_BOLD = re.compile(r"\*\*[^*\n]+\*\*")
_CODE = re.compile(r"`[^`\n]+`")
_QUOTE = re.compile(r"\"[^\"\n]{2,}\"|“[^”\n]{2,}”")
_LINK = re.compile(r"https?://\S+")
_NEGATION = re.compile(r"\b(?:no|not|never|nothing|none|nobody|nowhere|without|cannot)\b|n't\b", re.IGNORECASE)
_LIST_LINE = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s", re.MULTILINE)
# D322 (live, 2026-12-29: "I got this like a minute after I felt the beep"): what the toy is doing this second never waits for the model.
_RIGHT_NOW = re.compile(r"felt a short buzz|couldn't reach your Deep Diver")
_WORD = re.compile(r"[a-z][a-z'-]{3,}")
_TOWARD_TOKEN = re.compile(r"\bnext token\b", re.IGNORECASE)      # D291 (live, 2026-12-24): "adds to your next token" became "earns you a token"
KEPT_WORDS = 0.75      # live try, 2026-12-12: "both are mandatory" became "you need to do both" with every fact kept; most of the words must stay too


def voiceable(kind: str, text: str) -> bool:
    """Whether a notice of this kind and shape is put into her words."""
    return (kind in VOICED_KINDS and isinstance(text, str) and 0 < len(text) <= MAX_VOICED and _LIST_LINE.search(text) is None
            and _RIGHT_NOW.search(text) is None)


def _facts(text: str) -> list[str]:
    out = []
    for pattern in (_TIME, _BOLD, _CODE, _QUOTE, _LINK):
        out += pattern.findall(text)
    return out


def _numbers(text: str) -> list[str]:
    return [n for n in _NUMBER.findall(_TIME.sub(" ", text))]


def keeps_the_facts(original: str, said: str | None) -> bool:
    """A rewrite of a notice that may be sent instead of it."""
    if not isinstance(said, str) or not said.strip():
        return False
    said = said.strip()
    if not 0.5 * len(original) <= len(said) <= 1.5 * len(original) + 80:
        return False
    if any(fact not in said for fact in _facts(original)):
        return False
    have, want = sorted(_numbers(said)), sorted(_numbers(original))
    if have != want:                                    # none dropped, none added
        return False
    if len(_NEGATION.findall(said)) != len(_NEGATION.findall(original)):
        return False
    if len(_TOWARD_TOKEN.findall(said)) != len(_TOWARD_TOKEN.findall(original)):      # a part of a token never turns into a whole one
        return False
    return _kept_words(original, said) >= KEPT_WORDS


_SERIOUS = re.compile(r"\b(?:warning|penalty window|supervision mode|incident|rule problem)\b", re.IGNORECASE)


def adds_a_remark(original: str, said: str) -> bool:
    """Live, 2026-12-22: a Warning notice went out with "I hope you're being careful with what you're asking for" added. In a notice of a
    consequence, every sentence must say something the original says; elsewhere a tease may be added."""
    if _SERIOUS.search(original) is None:
        return False
    known = _stems(original)
    return any(len(words := _stems(s)) >= 2 and not words & known for s in re.split(r"(?<=[.!?])\s+", said))


def _stems(text: str) -> set[str]:
    return {w.rstrip("s") for w in _WORD.findall(text.lower())}


def _kept_words(original: str, said: str) -> float:
    """The share of the original's words (four letters or more) that are still there."""
    want = _stems(original)
    return 1.0 if not want else len(want & _stems(said)) / len(want)


def keeps_the_question(original: str, said: str | None) -> bool:
    """A check-in question in her words: still a question, short, and without any number the original doesn't have."""
    if not isinstance(said, str) or not said.strip() or "?" not in said:
        return False
    said = said.strip()
    if len(said) > max(320, 1.6 * len(original)) or len(said) < 12:
        return False
    return set(_numbers(said)) <= set(_numbers(original)) and _TIME.search(said) is None


def fits_notice(original: str, said: str | None) -> str | None:
    return said.strip() if keeps_the_facts(original, said) else None
