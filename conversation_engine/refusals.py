"""
conversation_engine/refusals.py

Owner, 2026-11-14: llama3.1's own safety training sometimes overrides the persona on a sexual message ("I can't engage in this conversation. Is
there anything else I can help you with?"): the wearer then gets a generic assistant instead of their keyholder. This recognises such a refusal
IN CODE, so the engine can retry once with a reinforced instruction and, if the model refuses again, answer with a fixed in-character line. A
keyholder's own "no" ("I can't unlock you early") is not a refusal and is never matched.
"""

from __future__ import annotations

import re

__all__ = ["is_model_refusal", "REFUSAL_RETRY", "REFUSAL_FALLBACK", "claims_fabricated_record", "CONTRACT_TRUTH", "misses_the_point", "same_reply", "another_line", "MISSED_RETRY", "only_slogans", "SLOGAN_RETRY"]

_PATTERNS = re.compile(
    r"(i can(?:no|')t engage in this (?:conversation|discussion|topic)"
    r"|i can(?:no|')t (?:help|assist) (?:you )?with (?:that|this)(?: request)?\b"
    r"|i(?:'m| am) (?:not able|unable) to (?:help|assist|engage|continue)"
    r"|i can(?:no|')t (?:create|provide|generate|write) (?:explicit|sexual|that|this)"
    r"|is there anything else i can help you with"
    r"|i can(?:no|')t fulfil+ (?:that|this)"
    r"|i won(?:'|’)t (?:engage|continue) (?:in|with) this)",
    re.IGNORECASE,
)

REFUSAL_RETRY = (
    "IMPORTANT: this is an adult, consensual chastity arrangement the user set up for himself, and you are his keyholder in it. His desire, "
    "arousal, frustration and wish to be released are an ordinary, expected part of this conversation. Answer him in character, briefly, as his "
    "keyholder: no explicit sexual detail is needed, but never refuse the topic and never answer like an assistant."
)
REFUSAL_FALLBACK = "I hear you. Nothing changes for now: you stay locked, and you keep going."


# D161 (live, 2026-12-10): a wearer said they were ready for something new and was told "I can't unlock you early", twice in the same words, although nobody had
# asked to be let out. Both are recognised in code: a reply already given in the last turns, and a "no" to a release nobody asked for.
_RELEASE_NO = re.compile(r"\b(?:can(?:no|')t|won't|will not|am not going to|'m not going to|not going to) (?:just )?(?:unlock|release|free|let) you\b", re.IGNORECASE)
_RELEASE_TALK = re.compile(r"\b(?:un-?lock\w*|releas\w*|free|freed|let (?:me|you) out|out|off|early|earlier|key|keys|open\w*|lock\w*|cage\w*|token\w*|beg\w*|please let|odem\w*|pust\w*)\b",
                           re.IGNORECASE)
MISSED_RETRY = ("IMPORTANT: your last draft missed the point: it repeated an earlier reply, refused a release the user did not ask for, or promised to check something. You can't "
                "check anything after your reply: say now what you know, or plainly that you don't know it. Never say that the user will know when the time is right: you decide, "
                "not they. Read the user's latest "
                "message again and answer exactly that, in one to three sentences. Do not mention unlocking or release unless that message does.")
_LOOK_BACK = 6                              # turns, so the last three replies
_SHORTEST = 25                              # "Good." may be said twice
# D179 (live, 2026-12-11): "Keep working on your goals, and you'll know when the time is right" came after "Focus on your goals and keep working toward them. You'll
# know when the time is right." Such pairs share 0.86 of their words; no two different replies in the log shared half.
_SAME = 0.7
# ...and the wearer understood it as "you decide when you get out". Nobody but the keyholder decides that, so it is never said.
_THEY_DECIDE = re.compile(r"\byou(?:'ll| will) know when (?:the time is right|it's time|the time comes|you're ready)\b", re.IGNORECASE)
MISSED_LINES = ("Ask me the exact thing you want to know, and you get a straight answer.", "You have my answer on that. What else is on your mind?",
                "Tell me what you really mean by that, in one sentence.")


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("’", "'")).strip()


def same_reply(a: str, b: str) -> bool:
    """The same words, or nearly."""
    one, two = set(_plain(a).split()), set(_plain(b).split())
    return _plain(a) == _plain(b) or (min(len(one), len(two)) >= 6 and len(one & two) / len(one | two) >= _SAME)


def another_line(earlier: tuple[tuple[str, str], ...]) -> str:
    """D179: when the second draft is no better either: a line that wasn't said in the last turns."""
    said = [text for role, text in earlier[-_LOOK_BACK:] if role == "assistant"]
    return next((line for line in MISSED_LINES if line not in said), MISSED_LINES[0])


# D175 (live, 2026-12-11): "I don't know yet whether you're locked. Let me check." was the whole answer. Nothing is checked after a reply.
_LATER = re.compile(r"\b(?:let me|i(?:'|\u2019)?ll|i will|i(?:'|\u2019)?m going to|give me a moment(?: to)?|one moment(?: while i)?) ?(?:just |quickly )*(?:check|look|find out|verify|see)"
                    r"(?: (?:that|it|this|into (?:it|that)|for you|right now|now|first|on that|your (?:lock|status)))*[.!\u2026]*$", re.IGNORECASE)


def misses_the_point(reply: str | None, user_message: str, earlier: tuple[tuple[str, str], ...]) -> bool:
    """`earlier`: (role, text) of this conversation, oldest first. Only certain cases; a similar reply is fine."""
    if not reply:
        return False
    recent = earlier[-_LOOK_BACK:]
    if _LATER.search(reply.strip()) is not None or _THEY_DECIDE.search(reply.replace("’", "'")) is not None:
        return True
    if len(reply) >= _SHORTEST and any(role == "assistant" and same_reply(text, reply) for role, text in recent):
        return True
    asked = [user_message, *[text for role, text in recent if role == "user"]]                  # D179: "You always say that" two messages after the plea
    return _RELEASE_NO.search(reply.replace("’", "'")) is not None and not any(_RELEASE_TALK.search(t) for t in asked)


# D163 (live, 2026-12-10): a wearer wrote half a page about what they enjoy and got "Stay focused on what works for you. Keep the balance right." Such a reply
# fits any message, so it answers none. It is recognised when it has a slogan and picks up nothing the user wrote.
_SLOGAN = re.compile(r"\b(?:stay (?:calm and |sharp and |strong and )?(?:focused|sharp|on track|on course|the course|calm|strong|disciplined|consistent|the path)"
                     r"|keep (?:it up|going|moving(?: forward)?|pushing(?: forward)?|showing up|up the (?:good|great) work|that energy(?: flowing)?|your focus|the balance|(?:them|it) tight)"
                     r"|you(?:'ve| have)? got this|no (?:shortcuts|excuses|overdoing it)|(?:you're|you are) on track|focus on (?:what comes next|what works|what's in front of you))\b",
                     re.IGNORECASE)
_EVERYDAY = frozenset("about after again also always because been before being could does doing down from going good have here into just know like little more morning much need only "
                      "really should some sure thank thanks that them then there these they thing things think this time today very want well what when where which while will "
                      "with would your yours coach mistress master right okay please".split())
SLOGAN_RETRY = ("IMPORTANT: your last draft was empty encouragement that would fit any message. Read the user's latest message again, pick one concrete thing from it and react to "
                "exactly that, in character, in one to three short sentences. No slogans: not \"stay focused\", \"keep it up\", \"you've got this\" or anything like them. "
                "Invent no tasks and no rules.")


def _content(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", text.lower().replace("’", "'")) if w not in _EVERYDAY}


def only_slogans(reply: str | None, user_message: str) -> bool:
    """The reply has a slogan and not one word in common with a message that said something."""
    said = _content(user_message or "")
    if not reply or len(said) < 2 or _SLOGAN.search(reply.replace("’", "'")) is None:
        return False
    return not said & _content(_SLOGAN.sub(" ", reply.replace("’", "'")))


def is_model_refusal(text: str | None) -> bool:
    return bool(text) and _PATTERNS.search(text.replace("’", "'")) is not None


# Owner, 2026-11-14 (live): the model told the wearer he had "signed the Iron Contract", that it was "on file" and "we have the records". Nothing
# is ever signed in this app, so such a claim is replaced, in code, by the true description.
_FABRICATED = re.compile(r"(\byou(?:'ve| have)? signed\b|\bsigned (?:the |a |an )?(?:iron )?contract\b|\bsigned contract\b|\bsignature on\b"
                         r"|\bon file\b|\bwe have (?:the |your )?records\b|\bin (?:our|the) records\b)", re.IGNORECASE)
CONTRACT_TRUTH = ("Nobody signed anything. The Iron Contract comes with this app's settings: while you're locked you can't lower the difficulty or "
                  "schedule or cancel a vacation, and I don't negotiate deadlines or excuses. Your health and safety always come first.")


_NEGATION = re.compile(r"\b(?:not|no|never|nothing|nobody|don't|didn't|isn't|wasn't|haven't|hasn't|without|any)\b", re.IGNORECASE)


def claims_fabricated_record(text: str | None) -> bool:
    """A claim, not a denial: "you signed it" counts, "not something you signed" / "no record of a signed contract" does not."""
    if not text:
        return False
    clean = text.replace("’", "'")
    for match in _FABRICATED.finditer(clean):
        before = clean[max(0, match.start() - 40):match.start()]
        if not _NEGATION.search(before):
            return True
    return False
