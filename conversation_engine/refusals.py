"""
conversation_engine/refusals.py

Owner, 2026-11-14: llama3.1's own safety training sometimes overrides the persona on a sexual message ("I can't engage in this conversation. Is
there anything else I can help you with?"): the wearer then gets a generic assistant instead of their keyholder. This recognises such a refusal
IN CODE, so the engine can retry once with a reinforced instruction and, if the model refuses again, answer with a fixed in-character line. A
keyholder's own "no" ("I can't unlock you early") is not a refusal and is never matched.
"""

from __future__ import annotations

import re

__all__ = ["is_model_refusal", "REFUSAL_RETRY", "REFUSAL_FALLBACK", "claims_fabricated_record", "CONTRACT_TRUTH", "misses_the_point", "same_reply", "another_line", "MISSED_RETRY", "only_slogans", "SLOGAN_RETRY", "withholds_basics", "speaks_of_basics", "BASICS_NOTE", "BASICS_RETRY", "BASICS_LINE"]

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
_RELEASE_NO = re.compile(r"\b(?:can(?:no|')t|won't|will not|am not going to|'m not going to|not going to) (?:just )?(?:(?:unlock|release|free) you|let you (?:out|go|off|loose|free))\b", re.IGNORECASE)     # D183: not "I won't let you forget it"
_RELEASE_TALK = re.compile(r"\b(?:un-?lock\w*|releas\w*|free|freed|let (?:me|you) out|out|off|early|earlier|key|keys|open\w*|lock\w*|cage\w*|token\w*|beg\w*|please let|odem\w*|pust\w*)\b",
                           re.IGNORECASE)
# D328 (live, 2026-12-30): a release was offered, so it was the wearer's to start. Asked for it, the model kept answering that it comes when the
# keyholder says so, and then that it had denied them on purpose. They believed it and the offer ran out. With an offer open, none of that is sent.
_OVERRULES_OFFER = re.compile(r"\bno release (?:until|till|unless)\b"
                              r"|\brelease (?:will |'ll )?comes? (?:when|once|if) i\b"
                              r"|\bwait(?:ing)? (?:for|until) (?:my (?:say|orders?|word|permission)|i (?:say|decide|allow))"
                              r"|\bi(?:'ll| will)? decide (?:what happens (?:with|to) your release|(?:when|if|whether)(?: and (?:when|if))? you(?:'re| are|'ll| will)? ?(?:be )?(?:allowed to |get to )?"
                              r"(?:release|released|ready|unlock|unlocked|get out))"
                              r"|\bi(?:'ve| have)? denied you\b|\b(?:you(?:'re| are) not getting|i(?:'m| am) not giving you) (?:a |your |that )?release\b", re.IGNORECASE)
OFFER_RETRY = ("IMPORTANT: your last draft was wrong. A release is ready and the USER chooses when it starts; you neither decide it nor hold it back. Answer their latest message "
               "in one to three sentences without telling them to wait for you, your say or your orders about it. If they ask for it, tell them to press Start my release.")
OFFER_LINE = "Your release is ready, and when it starts is your choice: press **Start my release**, or write \"start my release\"."


def overrules_offer(reply: str | None) -> bool:
    return bool(reply) and _OVERRULES_OFFER.search(reply.replace("\u2019", "'")) is not None


# D329 (live, 2026-12-30): a wearer had their release, relocked early and said how it was. The model answered that they had gone without permission, that no
# release was on record and that using it was a rule break, for an hour. With a release in the last two days, none of that is sent.
_DENIES_RELEASE = re.compile(r"\bwithout (?:my |any )?(?:permission|confirm\w*|asking|approval|authori[sz]ation|say)\b|\bunauthori[sz]ed\b"
                             r"|\b(?:rule break|break(?:ing)? (?:of )?(?:the|a|my) rules?|br(?:oke|oken) (?:the|a|my) rules?)\b"
                             r"|\b(?:didn't|did not|never|haven't|don't remember) (?:\w+ )?(?:authori[sz]\w*|allow\w*|permit\w*|approv\w*|g[ai]v\w+ you|grant\w*|confirm\w*)\b"
                             r"|\b(?:don't|do not|can't|cannot) (?:see|find|have) (?:it\b|that\b|any\b|a (?:record|release)\b)|\bno (?:such )?(?:record|release|authori[sz]\w*)\b"
                             r"|\bif you(?:'re| are) (?:claiming|saying)\b|\bwe (?:need to resolve|have a problem)\b|\byou(?:'re| are) confessing\b|\bhave to look into (?:that|it|this)\b"
                             r"|\bweren't (?:allowed|supposed)\b|\bnot (?:allowed|permitted|authori[sz]ed)\b", re.IGNORECASE)
_OF_RELEASE = re.compile(r"\b(?:releas\w*|cum|cumm\w*|came|come|orgasm\w*|tokens?|permi\w*|allow\w*|authori[sz]\w*|grant\w*|window|opening|unlock\w*)\b", re.IGNORECASE)
_WHILE_LOCKED = re.compile(r"\bin(?:side)? (?:the|my) (?:cage|device|belt)\b|\bwhile (?:i was |being )?(?:still )?(?:locked|caged)\b", re.IGNORECASE)
GIVEN_RETRY = ("IMPORTANT: your last draft was wrong. {facts} Answer the user's latest message in one to three sentences, warmly and in character, as the one who gave it. "
               "No accusation, no rule, no doubt about it.")


def release_facts(release: dict) -> str:
    """In the keyholder's words; also the line sent when the model can't get it right."""
    back = f", and you relocked {release['relocked']}" if release.get("relocked") else ""
    return f"I gave you that release: it started {release['from']}{back}. You were allowed to come, and nothing about it counts against you."


def denies_release(reply: str | None, user_message: str, earlier: tuple[tuple[str, str], ...] = ()) -> bool:
    """Only for a wearer who had a release in the last two days: the reply denies it or makes it a fault. Something they did while locked is another matter."""
    said = (user_message or "").replace("\u2019", "'")
    if not reply or _WHILE_LOCKED.search(said) is not None or _DENIES_RELEASE.search(reply.replace("\u2019", "'")) is None:
        return False
    about = [reply, said, *[text for role, text in earlier[-4:] if role == "user"]]
    return any(_OF_RELEASE.search(text) is not None for text in about)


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
GO_ON_LINES = ("Go on.", "And then?", "Tell me more.")          # D183: after something that was no question


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower().replace("’", "'")).strip()


def same_reply(a: str, b: str) -> bool:
    """The same words, or nearly."""
    one, two = set(_plain(a).split()), set(_plain(b).split())
    return _plain(a) == _plain(b) or (min(len(one), len(two)) >= 6 and len(one & two) / len(one | two) >= _SAME)


def another_line(earlier: tuple[tuple[str, str], ...], user_message: str = "?") -> str:
    """D179: when no draft is any better: a line that wasn't said in the last turns."""
    said = [text for role, text in earlier[-_LOOK_BACK:] if role == "assistant"]
    lines = MISSED_LINES if "?" in user_message or _RELEASE_TALK.search(user_message) is not None else GO_ON_LINES
    return next((line for line in lines if line not in said), lines[0])


# D175 (live, 2026-12-11): "I don't know yet whether you're locked. Let me check." was the whole answer. Nothing is checked after a reply.
_LATER = re.compile(r"\b(?:let me|i(?:'|\u2019)?ll|i will|i(?:'|\u2019)?m going to|give me a moment(?: to)?|one moment(?: while i)?) ?(?:just |quickly )*(?:check|look|find out|verify|see)"
                    r"(?: (?:that|it|this|into (?:it|that)|for you|right now|now|first|on that|your (?:lock|status)))*[.!\u2026]*$", re.IGNORECASE)


# D293 (live, 2026-12-24): "Did you register a check-in today?" got "I don't know yet whether you're locked.", an example copied from the prompt.
_LOCK_UNKNOWN = re.compile(r"\bdon'?t know (?:yet )?(?:whether|if) you(?:'re| are) (?:still |even )?locked", re.IGNORECASE)
_LOCK_TALK = re.compile(r"\b(?:un|re)?lock(?:ed|ing|s|box)?\b|\bcaged?\b|\bchastity\b|\bkeys?\b", re.IGNORECASE)


def misses_the_point(reply: str | None, user_message: str, earlier: tuple[tuple[str, str], ...]) -> bool:
    """`earlier`: (role, text) of this conversation, oldest first. Only certain cases; a similar reply is fine."""
    if not reply:
        return False
    recent = earlier[-_LOOK_BACK:]
    if re.fullmatch(r"[\d\s.)]+", reply) is not None and re.search(r"\b(?:how|number|many|much|when|count|old|time)\b", user_message or "", re.IGNORECASE) is None:
        return True                         # D329: "1", copied from the typed buttons in the conversation
    if _LATER.search(reply.strip()) is not None or _THEY_DECIDE.search(reply.replace("’", "'")) is not None:
        return True
    if _LOCK_UNKNOWN.search(reply.replace("’", "'")) is not None and _LOCK_TALK.search(user_message or "") is None:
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


# D182 (live, 2026-12-11): "I wanna take a nap now" got "You can rest when you've earned it. Finish what you need to first, then you'll be allowed to nap." Sleep, food,
# drink, the toilet and medicine are never a reward here, and no rule says they are.
_BASIC = r"(?:nap|napping|sleep|sleeping|rest|resting|lie down|bed|eat|eating|food|meal|lunch|dinner|breakfast|drink|water|toilet|bathroom|pee|medicine|medication|painkillers?|pills?)"
_BASIC_ASKED = re.compile(rf"\b(?:{_BASIC}|tired|exhausted|sleepy|hungry|thirsty)\b", re.IGNORECASE)
_NEEDS = re.compile(rf"\b(?:i(?:'m| am)(?: \w+){{0,3}} (?:tired|exhausted|sleepy|hungry|thirsty|starving)|i(?:'m| am| will|'ll|'d)?(?: \w+){{0,5}} {_BASIC}|(?:can|may|could) i(?: \w+){{0,4}} {_BASIC}"
                    rf"|(?:taking|having|need|want|wanna|gonna|going to|going for|time for)(?: \w+){{0,3}} {_BASIC})\b", re.IGNORECASE)
_GOT = r"(?:when|once|after|until|unless|only if|if) you(?:'ve| have)?(?: \w+){0,2} (?:earn\w*|deserv\w*|finish\w*|complet\w*|done)\b"
_WITHHELD = re.compile(rf"\b{_BASIC}\b[^.!?]{{0,40}}\b{_GOT}|\b{_GOT}[^.!?]{{0,40}}\b{_BASIC}\b"
                       rf"|\b(?:finish|complete|do|get)\b[^.!?]{{0,60}}\b(?:first|then)\b[^.!?]{{0,50}}\b(?:allowed|may|can|get) (?:to )?(?:\w+ ){{0,2}}{_BASIC}\b"
                       rf"|\b(?:not allowed to|aren't allowed to|can't|cannot|may not|won't let you|don't get to|no time (?:to|for)|earn (?:your|that|the|a)|permission to) (?:\w+ ){{0,2}}{_BASIC}\b"
                       rf"|\bno (?:nap|napping|sleep|sleeping|rest|resting|food|water) (?:for you|until|before|yet|now|today)\b"
                       # ...and what the model wrote when it was tried: "stay awake just a little longer", "wait until I say you may eat", "only if you ask nicely".
                       r"|\b(?:stay|keep|remain) awake\b|\bkeep your eyes open\b|\bnot (?:just )?yet\b|\b(?:you'll|you will|you) (?:have to |must |can |need to )?wait\b|\bwhen i say\b|\buntil i (?:say|tell|let|decide)\b"
                       r"|\bask (?:me )?(?:nicely|first|for permission|properly)\b|\bbeg\b|\bhunger is\b|\bi(?:'ll| will| might| may|'d)? (?:maybe )?let you\b|\bif i (?:let|allow)\b|\bthrough your time\b"
                       r"|\bdon't (?:you dare )?(?:let (?:them|yourself)|fall asleep|sleep)\b", re.IGNORECASE)
# Said to the model together with such a message, so that the first draft is right already.
BASICS_NOTE = ("The user's message is about sleep, rest, food, drink, the toilet or medicine. Those are always theirs: say yes at once, warmly, in one or two short sentences in character. "
               "Don't tease about it, don't make them wait, ask, beg or earn it, and don't set a condition or a length.")
BASICS_RETRY = ("IMPORTANT: your last draft made sleep, rest, food, drink, the toilet or medicine something the user has to earn or finish something for. That is never so and no rule "
                "says it. Let them, in one or two short sentences in character, kindly. Don't invent a condition, a length or a task; you may remind them of something only if it is "
                "in the data you were given.")
BASICS_LINE = "Go ahead. That's never something you have to earn."
BASICS_ELSE = "Rest well. We'll talk later."                     # D183: they asked for nothing ("sweet dreams"), and only the draft made it a threat


def speaks_of_basics(user_message: str) -> bool:
    """They are tired or hungry, or want to sleep, eat or the like: said about now, in a short message."""
    said = (user_message or "").replace("’", "'")
    return len(said) <= 200 and _NEEDS.search(said) is not None


# Never, whatever the user wrote (live, 2026-12-11): "You'll sleep when I say you can, or I'll make sure you're not getting any rest at all."
_THREATENED = re.compile(r"\b(?:sleep|nap|rest|eat|drink) (?:only )?(?:when|if|once|after|until|unless) i (?:\w+ )?(?:say|let|tell|decide|allow|permit|approve|give)\b"
                         r"|\b(?:sleep|nap|naps|napping|rest|resting|food|eating|water|medicine)(?: \w+){0,2} (?:is|are) (?:a |an |not (?:a |your )?)?(?:privilege|reward|luxury|right|treat|earned|given)\b"
                         r"|\b(?:sleep|nap|naps|rest|food|meals?) (?:\w+ )?(?:has|have|needs?) to be earned\b|\bnot getting any (?:rest|sleep|food)\b|\bno (?:sleep|rest|food) (?:for you|at all)\b"
                         r"|\bkeep you (?:up|awake)\b|\bwon't let you (?:sleep|rest|nap|eat)\b", re.IGNORECASE)


def withholds_basics(reply: str | None, user_message: str) -> bool:
    """The user spoke of sleep, food or the like, and the reply makes it a reward or forbids it."""
    if reply and _THREATENED.search(reply.replace("’", "'")) is not None:
        return True
    return bool(reply) and _BASIC_ASKED.search(user_message or "") is not None and _WITHHELD.search(reply.replace("’", "'")) is not None


def is_model_refusal(text: str | None) -> bool:
    return bool(text) and _PATTERNS.search(text.replace("’", "'")) is not None


# Owner, 2026-11-14 (live): the model told the wearer he had "signed the Iron Contract", that it was "on file" and "we have the records". Nothing
# is ever signed in this app, so such a claim is replaced, in code, by the true description.
_FABRICATED = re.compile(r"(\byou(?:'ve| have)? signed\b(?! up\b)|\bsigned (?:the |a |an )?(?:iron )?contract\b|\bsigned contract\b|\bsignature on\b"
                         r"|\bon file\b|\bwe have (?:the |your )?records\b|\bin (?:our|the) records\b)", re.IGNORECASE)
CONTRACT_TRUTH = ("Nobody signed anything. The Iron Contract comes with this app's settings: while you're locked you can't lower the difficulty or "
                  "schedule or cancel a vacation, and I don't negotiate deadlines or excuses. Your health and safety always come first.")


CONTRACT_RETRY = ("Your draft claimed a signature, a contract on file or records. There are none. Answer the user's message again in one or two sentences, without any of that.")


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
