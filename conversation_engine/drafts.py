"""
conversation_engine/drafts.py

D183 (owner, 2026-12-11: "make the system better and the experience smoother and more believable"). Every reply of the current model was read: the good ones answered one thing
the user said, the bad ones ended with "now, keep focusing on your goals", said "darling" every single time, or threatened with something that doesn't exist. This module
works on drafts only:

- `tidy`: takes empty sentences out of a reply, a pet name that was in the last replies too, and the long dashes nobody types in a chat;
- `weigh`: how much is wrong with a draft (0 = nothing found), so that the engine can write another one and send the better;
- `brief`: the last thing the model reads: the facts it may use now and how to write this reply.

Pure text; no model, no database. Safety decisions are not made here (refusals.py, application/reply_guard.py).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from conversation_engine.insults import apologises, insults_keyholder, still_owes_an_apology
from conversation_engine.structured_output import hints_at_release
from conversation_engine.refusals import _content, is_model_refusal, misses_the_point, only_slogans, withholds_basics

__all__ = ["tidy", "weigh", "brief", "about_their_life", "unwell", "respect_note", "reminded_already", "GOOD_ENOUGH", "DRAFTS"]

DRAFTS = 3                  # at most, the first one included; one takes about a second
GOOD_ENOUGH = 5             # a draft at or below this is sent at once

Turns = Sequence[tuple[str, str]]         # (role, text), oldest first


# Family, school, work, friends, grief, illness: there the keyholder is a person who knows them, not a role.
_THEIR_LIFE = re.compile(r"\b(?:grand(?:ma|pa|mother|father|parents)|m[ou]m|mother|dad|father|parents?|sister|brother|son|daughter|kids?|children|family|uncle|aunt|cousin|friends?|girlfriend|boyfriend"
                         r"|wife|husband|school|class(?:es|mates?)?|teacher|exam|homework|university|college|work|boss|office|job|colleagues?|meeting|funeral|died|hospital|dog|dogs|cat|test|tests)\b", re.IGNORECASE)
# Pain, illness, feeling low: kind and plain, never a role.
_UNWELL = re.compile(r"\b(?:hurts?|pain(?:ful)?|swollen|injur\w*|sick|ill|fever|dizzy|bleed\w*|sad|depress\w*|lonely|alone|crying|cried|scared|afraid|anxious|anxiety|panic\w*|nervous|exhausted"
                     r"|overwhelmed|worthless|hopeless|nobody (?:cares|likes|loves)|feel(?:ing)? (?:\w+ )?(?:down|low|awful|terrible|bad|empty))\b", re.IGNORECASE)
_PLAY = re.compile(r"\b(?:cage\w*|lock\w*|unlock\w*|releas\w*|key|plug\w*|toy|cum\w*|orgasm\w*|horny|chast\w*|mistress|master|keyholder|beg\w*|kneel\w*|collar\w*)\b", re.IGNORECASE)


def about_their_life(user_message: str) -> bool:
    return _THEIR_LIFE.search(user_message or "") is not None and _PLAY.search(user_message or "") is None


def unwell(user_message: str) -> bool:
    return _UNWELL.search(user_message or "") is not None


def respect_note(user_message: str, earlier: Turns) -> str | None:
    """D185: how the keyholder takes an insult, the messages after it, and the apology. None: there was none. Never when someone is unwell (philosophy 2.19)."""
    if unwell(user_message):
        return None
    if insults_keyholder(user_message):
        return ("They just insulted you. You are not amused: don't laugh, don't play along, don't tease, don't insult back, and name no punishment. One or two short, cold sentences: nobody "
                "speaks to you like that, and you want an apology. Nothing else, no pet name, no question.")
    if still_owes_an_apology([text for role, text in earlier if role == "user"]):
        if apologises(user_message):
            return "They apologise for insulting you. Accept it in one or two calm sentences, without a lecture, and it is over."
        return ("They insulted you earlier and have not apologised. Stay cool and short, no pet name, no teasing: answer what matters in one sentence and say that you are still waiting for an apology.")
    return None


def reminded_already(fragments: Mapping[str, Any], user_message: str, earlier: Turns) -> frozenset[str]:
    """The words of today's open task when the last reply already named it and the user doesn't speak of it: once is a reminder, every time is nagging."""
    words: set[str] = set()
    for t in (fragments.get("todays_tasks") or {}).get("tasks", ()):
        words |= _content(str(t["task"])) | {"photo", "worko", "train"}
    mine = _said_by_me(earlier, 1)
    words -= {"done", "only"}
    return frozenset(words) if mine and words & _content(mine[0]) and not words & _content(user_message) else frozenset()


# ---------------------------------------------------------------------------- tidying

_LEAD = r"(?:(?:now|so|and|but|then|just|for now|until then|remember|meanwhile)\b[,:]? ?)*"
# Whole sentences that would fit under any message. A sentence with a number or with a word the user used always stays.
_EMPTY = re.compile(_LEAD + r"(?:"
                    r"(?:keep|stay|remain|get back|go back|back) (?:on |to )?(?:\w+ ?){0,4}(?:focus\w*|goals?|track|course|sharp|strong|steady|work|working|pushing|going|moving|earning|it|it up|that energy|forward|rhythm|consistent|disciplined)"
                    r"|keep earning it|keep (?:that|this|the|your) (?:focus|energy|pressure|tension|rhythm)(?: \w+){0,3}"
                    r"|(?:keep )?focus(?:ing)? on (?:your goals?|what(?:'s| is)? (?:matters|important|next|in front of you|you can do(?: now)?|comes next|works(?: for you)?))(?: now)?"
                    r"|i appreciate (?:the|your|that|it)(?: \w+)?|i'?ll be (?:watching|here)(?: (?:when|if) you(?:'re| are)? (?:ready|need me))?"
                    r"|your reward will come when (?:it's|it is|you've|you have) earned(?: it)?|let me know if you need (?:anything|help)(?: \w+){0,4}"
                    r"|(?:you(?:'ve| have) )?got this|that's (?:all|what) (?:that )?(?:matters|counts)|no (?:shortcuts|excuses)(?:,? no (?:shortcuts|excuses))?|one step at a time"
                    r")(?:,? (?:darling|sweetheart|pet|boy|slave|mate|love|honey|my \w+))?", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")
_PET = r"(?:(?:my|you) )?(?:sweet |dear |good |lovely )?(?:darling|sweetheart|sweetie|honey|baby|pet|love|dear|mate|toy|sub|boy|slave)"
_PET_INSIDE = re.compile(rf",\s*{_PET}(?=\s*(?:[.,!?…;:]|$))", re.IGNORECASE)
_PET_FIRST = re.compile(rf"^{_PET},\s+(\w)", re.IGNORECASE)
_DASH = re.compile(r"\s*[—–]\s*")


def _bare(sentence: str) -> str:
    return sentence.replace("’", "'").strip().rstrip(".!?… ")


def _has_pet(text: str) -> bool:
    return _PET_INSIDE.search(text) is not None or _PET_FIRST.search(text) is not None


def _said_by_me(earlier: Turns, n: int) -> list[str]:
    return [text for role, text in earlier if role == "assistant"][-n:]


def tidy(reply: str, user_message: str = "", earlier: Turns = (), *, no_pet_names: bool = False) -> str:
    """The same reply without its filler. Never empty, and never a changed fact: only whole empty sentences, a pet name between commas and dashes go."""
    text = _DASH.sub(lambda m: ", " if m.start() > 0 and m.end() < len(reply) else "", reply.strip())
    said = _content(user_message)
    parts = _SENTENCE.split(text)
    kept = [p for p in parts if re.search(r"\d", p) or said & _content(p) or _EMPTY.fullmatch(_bare(p)) is None]
    text = " ".join(kept) if kept else parts[0]
    mine = _said_by_me(earlier, 2)
    if no_pet_names or (len(mine) == 2 and all(_has_pet(m) for m in mine)):
        bare = _PET_INSIDE.sub("", _PET_FIRST.sub(lambda m: m.group(1).upper(), text))
        text = bare if len(bare) >= 2 else text
    return text


# ---------------------------------------------------------------------------- weighing

# A threat with nothing behind it ("I'll do whatever it takes", "you'll regret that") is what makes the keyholder sound like a toy.
_THREAT = re.compile(r"whatever it takes|you'?ll (?:regret|be sorry|see\b|be the one who)|don'?t make me|\bor i'?ll\b|i'?ll (?:have to |need to )?(?:remind you|make sure you|make you (?:pay|regret))"
                     r"|pushing your luck|make (?:things|this|it|your \w+) (?:\w+ )?(?:harder|more difficult|worse)|(?:there will be|prepared for (?:the )?|face (?:the )?)consequences|you'?re not getting any|don'?t test me", re.IGNORECASE)
_UNNAMED_DUTY = re.compile(r"what(?:ever)? you (?:need|have|are supposed|'re supposed) to(?: do)?\b|\byour (?:goals?|tasks?)\b|on track|get back to work|finish (?:what|everything)|your (?:duties|responsibilities|obligations)", re.IGNORECASE)
_SOON = re.compile(r"\b(?:soon|tonight|tomorrow|later today|not today|any day now)\b[^.!?]{0,40}\b(?:releas\w*|unlock\w*|free|out)\b|\b(?:releas\w*|unlock\w*|free|out)\b[^.!?]{0,40}\b(?:soon|tonight|tomorrow|later today|any day now)\b", re.IGNORECASE)
_LATE = re.compile(r"\byou(?:'re| are) (?:late|overdue|behind)\b|\bkept me waiting\b", re.IGNORECASE)
_FILLER = re.compile(r"\b(?:i hear you|i understand|i appreciate|good to know|you've got the rhythm|that's what counts)\b", re.IGNORECASE)
_LONG = 330


def _opening(text: str) -> str:
    return " ".join(re.findall(r"[a-z']+", text.lower().replace("’", "'"))[:2])


def weigh(reply: str | None, user_message: str, earlier: Turns = (), reminded: frozenset[str] = frozenset()) -> int:
    """How much is wrong with the draft. 100 and more: it must not be sent. `reminded`: `reminded_already()`."""
    if not reply or not reply.strip():
        return 1000
    text = reply.replace("’", "'")
    weight = 0
    if is_model_refusal(text) or misses_the_point(text, user_message, tuple(earlier)) or withholds_basics(text, user_message):
        weight += 100
    weight += 20 * (_SOON.search(text) is not None or hints_at_release(text)) + 8 * (_LATE.search(text) is not None) + 8 * bool(reminded & _content(text))        # a hint at the release; an invented delay; nagging
    weight += 12 * len(_THREAT.findall(text)) + 7 * len(_UNNAMED_DUTY.findall(text)) + 4 * len(_FILLER.findall(text))
    sentences = _SENTENCE.split(text.strip())
    weight += 5 * sum(_EMPTY.fullmatch(_bare(s)) is not None for s in sentences)
    if only_slogans(text, user_message):
        weight += 10
    if _opening(text) in {_opening(m) for m in _said_by_me(earlier, 3)}:
        weight += 6
    asked, answered = _content(user_message), _content(text)
    if len(asked) >= 3 and not asked & answered:                         # a message that said something, and nothing of it comes back
        weight += 5
    weight += max(0, len(text) - _LONG) // 30
    return weight


# ---------------------------------------------------------------------------- the brief

CONSEQUENCES = ("What really happens when a task or a check-in is missed: the app asks why, and without a good reason it goes on the record and the release moves further away. Say that "
                "calmly if it fits; it is the only consequence there is, so never invent or hint at another one.")
_ASKS_WHAT_IF = re.compile(r"\b(?:what if|or what|or else|what (?:are|will|would|can) you (?:going to |gonna )?do|make me|punish\w*|consequences?|i (?:won't|will not|don't want to|refuse|'m not going to|am not going to|will \w+ when i want)|nah|no way|never mind)\b", re.IGNORECASE)
_ASKS_WHAT_NOW = re.compile(r"\b(?:what (?:do you want|should i|do i|am i|is there|now|next)|what's (?:next|left|due|my)|anything (?:for me|to do|else)|bored|task\w*|workout\w*|train\w*|gym|photo|picture|due|deadline|leg day|by when|until when)\b", re.IGNORECASE)


def brief(fragments: Mapping[str, Any], earlier: Turns = (), user_message: str = "", identity_id: str | None = None) -> str:
    """`fragments`: namespace -> the plain data of a context fragment. Facts only when the message calls for them: a model that reads the open task last talks of nothing else."""
    said = (user_message or "").replace("’", "'")
    life, mine, facts = about_their_life(said) or unwell(said), _said_by_me(earlier, 3), []
    respect = respect_note(said, earlier)
    window = bool((fragments.get("address") or {}).get("window"))
    time_of_day = (fragments.get("coach") or {}).get("time_of_day")
    if time_of_day:
        facts.append(f"It is {time_of_day} for the user.")
    wants_to_know = _ASKS_WHAT_IF.search(said) is not None
    if not life and (wants_to_know or _ASKS_WHAT_NOW.search(said) is not None):
        for t in (fragments.get("todays_tasks") or {}).get("tasks", ()):
            due = f", due by {t['due']}" if t.get("due") else ""
            facts.append(f"Today's {str(t['kind']).split(' (')[0]}: {t['task']} Where it stands: {str(t['state']).split(':')[0]}{due}.")
    if wants_to_know and not life:
        facts.append(CONSEQUENCES)
    how = ["One to three short sentences, the way a person texts. React to their exact words first. Answer a direct question directly, or say plainly that you don't know."]
    if len(facts) > 1 and _ASKS_WHAT_NOW.search(said) is not None:
        how.append("They want to know what is expected of them: name it, with the time from above.")
    if unwell(said):
        how.append("They are in pain, ill or feeling low. No role, no pet name, no joke, no task: be kind, take it seriously, and ask one caring question. Pain that stays or gets worse belongs "
                   "to a doctor.")
    elif respect:
        how.append(respect)
    elif life:
        how.append("They are telling you about their own life. Be a person who likes them and wants to know more: warm, curious about one detail, no pet name, nothing about the lock, "
                   "obedience or a task.")
    else:
        how.append("If they tease, joke or are cheeky, enjoy it: amused and quick, or dry. Never offended, never a lecture, never a threat.")
        how.append("Don't bring up a task, a photo or a deadline unless it is listed above.")
        if window:
            how.append("A Penalty Window is running: businesslike, no pet names, no praise.")
        else:
            # Owner, 2026-12-21: on gemma the persona, far up in the prompt, hardly showed; the manner is repeated here, next to the reply.
            from ai.persona_voices import PERSONA_VOICES
            voice = PERSONA_VOICES.get(identity_id or "")
            if voice is not None and voice.habits:
                how.append(f"Sound like {identity_id.capitalize()}, not like any keyholder: {voice.habits}")
            if mine and _has_pet(mine[-1]):
                how.append("No pet name this time.")
    how.append("Nothing that would fit under any message, no \"keep going\" line at the end, and no hint of when the release comes.")
    openings = list(dict.fromkeys(_opening(m) for m in mine if _opening(m)))
    if openings:
        how.append("Begin differently than your last replies, which began with " + ", ".join(f'"{o}"' for o in openings) + ".")
    return ("RIGHT NOW:\n- " + "\n- ".join(facts) + "\n" if facts else "") + "THIS REPLY:\n- " + "\n- ".join(how)
