"""
system/wearer_rules.py

D161 (2026-12-10): fixed answers to what a new wearer asks about the rules. The local model answered "How do I earn a release?" with "You'll know when it's
time" and "How many tokens do I have?" with "I don't know about tokens". Rules are facts, so code answers them; the model keeps the conversation.

Pure text. Nothing hidden is named: no release time, no score, no pool figure, no threshold (philosophy section 6). Another wearer only
(system/wearer_everyday.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from infrastructure.text import plain_text

__all__ = ["rule_question", "rule_answer", "RuleFacts"]


@dataclass(frozen=True, kw_only=True)
class RuleFacts:
    quiet: str                              # "22:00 to 07:00"
    answer_minutes: int                     # the time to answer a check-in
    release_hours: int                      # how long an earned release opens the lock
    tasks: str                              # OwnWords.about_tasks()
    photos: bool = True                     # D162: False when their tasks need no photo


_LEAD = r"(?:(?:sir|mistress|miss|ok|okay|and|so|but|also|hi|hello|thank you|thanks|one question|question|one more question|can you tell me|could you tell me|may i ask|if i may ask|"
_LEAD += r"i was wondering|i wonder|please|tell me|explain)\b[\s,.:!]*)*"
_TAIL = r"(?:[\s,.!?]*(?:sir|mistress|miss|please|then|exactly|again|right now|now|today|here|for me|with you|in this|thank you|thanks))*[\s,.!?]*"
_MY = r"(?:a|an|my|the|your|these|any|some|more|another)"
_TOPICS = tuple((topic, re.compile(_LEAD + "(?:" + pattern + ")" + _TAIL)) for topic, pattern in (
    ("release", rf"how (?:do|can|could|would) i (?:earn|get|win|deserve) (?:{_MY} )?(?:release|releases|token|tokens|release token)"
                rf"|how (?:do|does) (?:{_MY} )?(?:release|releases|token|tokens|release tokens) work|how (?:is|are) (?:{_MY} )?(?:release|releases|tokens) earned"
                rf"|what (?:is|are|s|'s) (?:{_MY} )?(?:token|tokens|release token|release tokens)(?: for)?|what do i (?:have to|need to|must) do (?:to (?:earn|get) (?:{_MY} )?(?:release|token)|to be released)"
                r"|when (?:will|do|can|could|may|am) i (?:be |get |going to be |going to get )?(?:released|unlocked|out|let out|free|freed|a release|my release)"
                rf"|how many tokens (?:do i have|have i got|have i earned|are there|do i need)|do i have (?:a|any) tokens?"),
    ("frozen", r"why (?:is|did you|have you)(?: my| the)? (?:lock|it|cage|timer)?(?: frozen| freeze it| freeze my lock| freeze)|why (?:did|have) you (?:freeze|frozen) (?:my lock|it)"
               r"|why am i frozen|what does (?:it mean that my lock is frozen|frozen mean|a frozen lock mean)|what is a frozen lock"),
    ("skip", r"(?:can|could|may|am) i (?:please |allowed to )?(?:skip|miss|refuse|decline|postpone|say no to) (?:a|the|my|your|this|that|today's|tonight's|one)? ?(?:daily |erotic )*tasks?"
             r"|what if i (?:can't|don't want to|cannot|don't) do (?:a|the|my|today's|this) tasks?"),
    ("time", r"how (?:long|much time) do i have(?: (?:for|to (?:do|finish|complete)) (?:a|the|my|this|today's|each) tasks?)?|when (?:is|does) (?:the|my|today's) task (?:due|end)"),
    ("help", r"what (?:can|should|do) i (?:say|write|tell|ask)(?: to)?(?: you)?|what (?:commands|words) (?:are there|can i use|do you (?:know|understand))|how (?:do|should|can) i (?:talk|write|speak) to you"
             r"|do i have to use (?:exact|special|the exact|certain) (?:words|commands)|what (?:can|do) you understand"),
    ("tasks", r"what (?:will|would|does|do|is|are) (?:a|an|the|my|your|these)? ?(?:daily |erotic |obedience )*tasks? (?:look like|involve|be like|like)"
              r"|how (?:do|does|will) (?:the |my |your )?(?:daily |erotic |obedience )*tasks? work|what kind of (?:daily |erotic )?tasks(?: (?:do you give|will i get|are there|will you give me))?"
              r"|who (?:sees|will see|can see|looks at|checks|judges) (?:my |the |these |those )?(?:task )?(?:photos?|pictures?|pics?)|where do (?:my |the )?(?:photos?|pictures?) go"),
    ("missed", r"what (?:happens|will happen|if)(?: if| when)? i (?:miss|missed|forget|fail|don't do|don't answer|can't do|can't answer|skip) (?:a |an |the |my |one |your )?(?:check-?ins?|check in|tasks?)"
               r"|what are the (?:consequences|punishments)(?: for missing (?:a |an )?(?:check-?in|task)s?)?"),
    ("check_ins", r"how (?:do|does) (?:the |my |your )?(?:check-?ins?|checkins?|check ins?) work|how often (?:do|should|must|will) (?:i|you) check in(?: with me)?|when (?:do|should|must) i check in"
                  r"|when (?:is|are) (?:my |the )?(?:next )?(?:check-?ins?|check ins?)|what (?:is|are) (?:a |the )?(?:check-?ins?|check ins?)|should i check in"),
    ("safeword", r"(?:do|can) i (?:have|get|use) a safe ?word|what (?:is|s|'s) (?:my |the |our )?safe ?word|is there a safe ?word|how do i (?:use a )?safe ?word"),
    ("trust", r"what (?:is|s|'s) (?:my )?trust(?: score| level)?|how (?:much|high) (?:do you trust me|is my trust(?: score)?)|how does trust work|do you trust me"),
))


def rule_question(text: str) -> str | None:
    """The topic a whole message (or its last sentence) asks about; None for anything else."""
    if not isinstance(text, str) or len(text) > 300:
        return None
    folded = " ".join(plain_text(text).split())
    for said in (folded, re.split(r"(?<=[.!])\s+", folded)[-1]):
        for topic, pattern in _TOPICS:
            if pattern.fullmatch(said) is not None:
                return topic
    return None


def rule_answer(topic: str, facts: RuleFacts) -> str:
    if topic == "release":
        return ("You earn it. Every clean day builds toward a release token: answer your check-ins, do your tasks and keep your word. Verified tasks and workouts "
                "build it faster; a day with a broken rule adds nothing. Once you have a token, I choose the moment, tell you, and open your lock for "
                f"{facts.release_hours} hours. I don't say in advance when, or how far along you are.")
    if topic == "frozen":
        return ("Because I hold it. While your lock is frozen, its timer can't let you out, only I can. Nothing else changes: hygiene openings, exemptions and earned "
                "releases still open it, and Chaster's own emergency unlock always works.")
    if topic == "tasks" and not facts.photos:
        return (f"{facts.tasks}\nFirst I ask whether you're alone. Then the task appears in Chaster with its instruction, taken from what you love or like and the gear you own, "
                "never from your limits. You have about an hour on top of the task's own time. Nobody sees a photo, because none is taken. `red` ends a task at once, with no "
                "consequence.")
    if topic == "tasks":
        return (f"{facts.tasks}\nFirst I ask whether you're alone. Then the task appears in Chaster with its instruction, taken from what you love or like and the gear you own, "
                "never from your limits. You have about an hour on top of the task's own time. The photo shows only what the task names, never your face or anything that "
                "identifies you, and Chaster's community votes on it, so other Chaster users see it. `red` ends a task at once, with no consequence.")
    if topic == "skip":
        return ("A task is an order, so no. It comes off, and never counts against you, when somebody is home, when something hurts, or when you say `red`. If you simply don't do it, I "
                "ask you what happened, and without a good reason it counts as missed. A kind of task you never want again: tell me, and it's gone for good.")
    if topic == "time":
        return ("About an hour on top of the task's own time, and never past the time you're alone. The message with the task says by when. If you need longer, somebody being home always "
                "counts; a busy day doesn't.")
    if topic == "help":
        return ("Write the way you talk; you don't need exact words. For example: \"Can I have a task?\", \"I've finished it, Sir\", \"My sister just got home\", \"Please don't give me "
                "that one again\", \"I need to clean the cage\", \"When will I be released?\", \"Check my seal\" (if you keep a backup key behind a numbered seal) or \"I'm alone tomorrow from 10 to 2\". If I'm not sure what you mean, I ask. `red` stops "
                "everything at once.")
    if topic == "missed":
        return ("I ask you what happened first. A reason I accept doesn't count against you, and a health or safety need never does. Without a reason it goes on your record: "
                "your Trust goes down, your next release takes longer, and repeated misses can start a penalty.")
    if topic == "check_ins":
        return (f"I write to you, at moments I don't announce and never between {facts.quiet}. You then have {facts.answer_minutes} minutes to answer in your own words: what you "
                "did and how you are. In the morning I also ask for a short report. You don't have to check in by yourself, but you can always write to me.")
    if topic == "safeword":
        return ("Yes: `red`. It ends your open task at once, with no consequence and no questions. If you need to get out of the device, Chaster's own emergency unlock is always "
                "yours, and `halt` stops every lock action.")
    return ("Trust is how far I can rely on your word. Answered check-ins, finished tasks and honesty build it; misses and excuses cost it. More Trust means fewer check-ins and "
            "more freedom. I don't tell you the number.")
