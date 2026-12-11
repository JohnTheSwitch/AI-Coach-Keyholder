"""
conversation_engine/insults.py

D185 (owner, 2026-12-11, about his own "sweet dreams, bitch": "I don't like that I could speak to my mistress like that"). Recognises an insult aimed at the keyholder, and an
apology. Only clear cases: teasing, complaining, begging, "you're mean" and insults about somebody else, about things or about himself are none of them.

Pure text. It decides nothing; the brief (drafts.py) uses it for the tone.
"""

from __future__ import annotations

import re

__all__ = ["insults_keyholder", "apologises", "still_owes_an_apology"]

_NOUN = r"(?:bitch|cunt|asshole|arsehole|whore|idiot|moron|imbecile|dumbass|dumb ?fuck|loser|piece of shit|pig|cow)"
_ADJECTIVE = r"(?:stupid|dumb|pathetic|useless|worthless|retarded|disgusting|an? (?:joke|idiot|moron|bitch|cunt|loser|asshole))"
_FILL = r"(?:(?:fucking|stupid|dumb|little|old|such|a|an|just|so|really|total|totally|complete|one|damn|lazy|ugly|fat) )*"
_START = r"(?:^|[.!?,;:]\s*|\b(?:oh|well|ok|okay|sure|no|yes|bye|hi|hey|hello|thanks|whatever|fine|then|so|just|and|night|morning|dreams|please)[,]?\s+)"
_INSULT = re.compile(
    rf"\byou(?:'re| are|r(?= an? | such ))? {_FILL}{_NOUN}\b|\b(?:you're|youre|you are|are you|ur) {_FILL}{_ADJECTIVE}\b"
    rf"|{_START}{_FILL}{_NOUN}\s*(?:[.!?]|$)"
    rf"|{_START}(?:go )?(?:fuck|screw|piss) (?:you|u|off|yourself)\b|{_START}shut (?:the (?:fuck|hell) )?up\b|{_START}(?:go to hell|stfu|suck my dick)\b", re.IGNORECASE)
_APOLOGY = re.compile(r"\b(?:sorry|apologi[sz]e|apologies|apology|forgive me|beg your pardon|i was (?:rude|disrespectful)|i shouldn't have (?:said|called|spoken|talked|written))\b", re.IGNORECASE)
_NO_APOLOGY = re.compile(r"\b(?:not|never|no|won't|don't|isn't|ain't)\b(?: \w+){0,3} (?:sorry|apologi[sz]e|apology)\b|\bsorry,? (?:but|not sorry)\b", re.IGNORECASE)


def insults_keyholder(message: str) -> bool:
    return _INSULT.search((message or "").replace("’", "'").strip()) is not None


def apologises(message: str) -> bool:
    text = (message or "").replace("’", "'")
    return _APOLOGY.search(text) is not None and _NO_APOLOGY.search(text) is None and not insults_keyholder(text)


def still_owes_an_apology(user_messages: list[str]) -> bool:
    """`user_messages`: the earlier ones of this conversation, oldest first. True while the last insult has had no apology."""
    for text in reversed(user_messages):
        if apologises(text):
            return False
        if insults_keyholder(text):
            return True
    return False
