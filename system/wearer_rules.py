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
from datetime import datetime, timedelta, timezone

from infrastructure.text import plain_text

__all__ = ["rule_question", "rule_answer", "hygiene_answer", "answers_again", "RuleFacts", "RULES_FIXED_AT", "ANSWER_AGAIN_FOR", "CHASTER_TASKS_FIXED_AT", "HOW_OFTEN_FIXED_AT"]


@dataclass(frozen=True, kw_only=True)
class RuleFacts:
    quiet: str                              # "22:00 to 07:00"
    answer_minutes: int                     # the time to answer a check-in
    release_hours: int                      # how long an earned release opens the lock
    tasks: str                              # OwnWords.about_tasks()
    photos: bool = True                     # D162: False when their tasks need no photo
    hygiene: tuple[int, int] | None = None  # D198: (planned hygiene openings a week, minutes each), or None when unknown
    partner_weekend: bool = False           # D198: the free partner opening on the weekend (D166/D167) is on for them
    weekend_hours: int = 3


_LEAD = r"(?:(?:sir|mistress|miss|ok|okay|and|so|but|also|hi|hello|thank you|thanks|one question|question|one more question|can you tell me|could you tell me|may i ask|if i may ask|"
_LEAD += r"i was wondering|i wonder|please|tell me|explain)\b[\s,.:!]*)*"
_TAIL = r"(?:[\s,.!?]*(?:sir|mistress|miss|please|then|exactly|again|right now|now|today|here|for me|with you|in this|thank you|thanks))*[\s,.!?]*"
_MY = r"(?:a|an|my|the|your|these|any|some|more|another)"
_SECTION = r"(?:'?tasks?'?|workouts?|training) (?:section|tab|list|page|part)"      # D204
_TOPICS = tuple((topic, re.compile(_LEAD + "(?:" + pattern + ")" + _TAIL)) for topic, pattern in (
    ("release", rf"how (?:do|can|could|would) i (?:earn|get|win|deserve) (?:{_MY} )?(?:release|releases|token|tokens|release token)"
                rf"|how (?:do|does) (?:{_MY} )?(?:release|releases|token|tokens|release tokens) work|how (?:is|are) (?:{_MY} )?(?:release|releases|tokens) earned"
                rf"|what (?:is|are|s|'s) (?:{_MY} )?(?:token|tokens|release token|release tokens)(?: for)?|what do i (?:have to|need to|must) do (?:to (?:earn|get) (?:{_MY} )?(?:release|token)|to be released)"
                r"|when (?:will|do|can|could|may|am) i (?:be |get |going to be |going to get )?(?:released|unlocked|out|let out|free|freed|(?:a|my|my next|the next|another) release)"
                # D309 (live, 2026-12-26: "how often will I be released if I'm good?" got only "I keep the schedule to myself")
                r"|(?:do you have |have you )?(?:any )?(?:idea |ideas |thoughts |plans? )?(?:on |about |of )?how often (?:will |can |do |would |could |may |should )?(?:i|i'll|i'd|you|you'll)(?: be| get| have| let| release| unlock)\b.*"
                rf"|how many tokens (?:do i have|have i got|have i earned|are there|do i need)|do i have (?:a|any) tokens?"
                # D198 (live, 2026-12-12: a question about earning tokens, inside a longer message, got "There isn't a token system" from the model)
                r"|(?:are there|is there|do you have|do you give(?: out)?) (?:any |a )?(?:release )?(?:tokens?|token system)(?: (?:that |which )?i (?:can|could|may) (?:earn|get|win))?(?: .*)?"
                r"|(?:can|could|may) i (?:earn|get|win) (?:a |any |some |more )?(?:release )?tokens?(?: .*)?"),
    # D198 (live, 2026-12-13: a question about how the hygiene opening works, and whether to ask first, got an offer to open it instead of an answer)
    ("hygiene", r"(?:could|can|would|will) you (?:please )?(?:remind me|tell me|explain)(?: again)? how (?:my |the |your |a |our )?(?:hygiene|weekend|partner) (?:opening|break|release|unlock)s? (?:works?|goes)(?: .*)?"
                r"|(?:remind me |tell me |explain )?how (?:does|do|will|would) (?:my |the |your |a |our )?(?:hygiene|weekend|partner) (?:opening|break|release|unlock)s? work(?: .*)?"
                r"|do i (?:need|have) to (?:ask|wait)(?: for)?(?: you| your)?(?: for)?(?: your)? (?:permission|approval|ok|okay)? ?(?:to|before|for)? ?.*\b(?:hygiene|weekend|partner) (?:opening|break|release|unlock)\b.*"
                r"|what (?:do|should|can) i do if (?:it is|it's|you are|you're|i'm|i am) (?:after hours|late|not online|offline|asleep)(?: .*)?"
                r"|(?:can|may|could) i (?:open|unlock|use) (?:it|the lock|my lock|the hygiene opening|my hygiene opening) (?:myself|by myself|on my own)(?: .*)?"),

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
    # D204 (live, 2026-12-14: "are you also placing it in the 'tasks' section of Chaster?" met a model that was not loaded)
    ("chaster_tasks", rf"(?:are|do|will|did) you (?:also )?(?:put|putting|place|placing|add|adding|send|sending|assign|assigning) (?:it|them|the tasks?|my tasks?|tasks|the workouts?|my workouts?|workouts?) (?:also )?(?:in|into|on|to) (?:the )?(?:{_SECTION} (?:of|in|on) chaster|chaster(?:'s)?(?: {_SECTION})?)(?: .*)?"
                      rf"|(?:do|should|must) i (?:need to |have to )?(?:also )?(?:mark|check|tick) (?:them|it|my tasks?|tasks|the tasks?|my workouts?|workouts?) (?:off |as done |as complete |complete |done )?(?:in|on) (?:the )?(?:{_SECTION} (?:of|in|on) chaster|chaster(?:'s)?(?: {_SECTION})?)(?: .*)?"
                      r"|(?:are|is) (?:my |the )?(?:tasks?|workouts?) (?:also )?in chaster(?: .*)?"),
    ("trust", r"what (?:is|s|'s) (?:my )?(?:trust|honesty)(?: score| level)?|how (?:much|high) (?:do you trust me|is my (?:trust|honesty)(?: score| level)?)|how does (?:trust|honesty)(?: score)? work|do you trust me"
              # D208 (owner, 2026-12-14: "How can I bring up my honesty score?" was told it "isn't one of your rules here")
              r"|how (?:can|do|could|should) i (?:bring up|raise|increase|improve|build(?: up)?|earn|get(?: back)?|boost|grow) (?:my |your )?(?:trust|honesty)(?: score| level)?(?: .*)?"
              r"|(?:do|did) you (?:have|keep|track|give me) (?:a |an )?(?:trust|honesty)(?: score| level)?(?: (?:for|on|of) me)?|(?:is there|do i have) (?:a |an )?(?:trust|honesty) (?:score|level)"),
))


def rule_question(text: str) -> str | None:
    """The topic a whole message (or its last sentence) asks about; in a longer message, a question in it (D198: "..., and can I earn tokens?").
    None for anything else."""
    if not isinstance(text, str) or len(text) > 1000:
        return None
    folded = " ".join(plain_text(text).split())
    said = [folded, re.split(r"(?<=[.!])\s+", folded)[-1]] if len(text) <= 300 else []
    for question in re.findall(r"[^.!?]+\?", folded):
        parts = re.split(r"[,;:]\s*", question.strip())
        said += [", ".join(parts[i:]) for i in range(len(parts))]                  # the question, and what follows each comma in it
    for one in said:
        for topic, pattern in _TOPICS:
            if pattern.fullmatch(one) is not None:
                return topic
    return None


# D198, once: questions a version before this one answered wrongly (the model, or an offer to open the lock) get their answer. Only messages before
# RULES_FIXED_AT, and only while the version is new.
RULES_FIXED_AT = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)
ANSWER_AGAIN_FOR = timedelta(days=2)
_FIRST_WORDS = {"release": "You earn it.", "hygiene": "For a hygiene break", "chaster_tasks": "every task I give you"}
# D204: a second round, for a question met by a model that was not loaded (its own notice key, so it is sent even after the first round's)
CHASTER_TASKS_FIXED_AT = datetime(2026, 12, 14, 18, 30, tzinfo=timezone.utc)
HOW_OFTEN_FIXED_AT = datetime(2026, 12, 27, 13, 0, tzinfo=timezone.utc)      # D309: a third, for "how often will I be released?"


def answers_again(messages: list[tuple[str, str, str]], facts: RuleFacts, topics: tuple[str, ...] = ("release", "hygiene")) -> str | None:
    """`messages`: (created_at, role, content) in order. The text that answers each question of `topics` whose reply did not; None when there is none."""
    said: list[str] = []
    for i, (_at, role, text) in enumerate(messages):
        topic = rule_question(text) if role == "user" else None
        if topic not in _FIRST_WORDS or topic not in topics or any(_FIRST_WORDS[topic] in answer for answer in said):
            continue
        reply = next((content for _a, r, content in messages[i + 1:] if r == "assistant"), None)
        if reply is not None and _FIRST_WORDS[topic] not in (reply or ""):
            said.append(rule_answer(topic, facts))
    if not said:
        return None
    return ("About your question earlier:" if len(said) == 1 else "About your questions earlier:") + "\n\n" + "\n\n".join(said)


def hygiene_answer(facts: RuleFacts) -> str:
    """D198: how a hygiene opening works, and the free weekend opening when it is on for them (D166, D167: they start it themselves, the bot asks nothing)."""
    said = "For a hygiene break, tell me here, for example \"I need a hygiene break\"."
    if facts.hygiene is not None:
        said += f" I open your lock for {facts.hygiene[1]} minutes; you have {facts.hygiene[0]} a week."
    said += " If I'm not online, I answer as soon as I'm back."
    if facts.partner_weekend:
        said += (f"\nOn Saturday and Sunday, one opening of {facts.weekend_hours} hours for time with your partner is free, also during a Penalty Window. You start it "
                 "yourself in Chaster with the hygiene opening: you don't ask me and you don't wait for me, also when I'm not online. Lock it again within the "
                 f"{facts.weekend_hours} hours. A second one that weekend costs a release token, and time out of the cage just for yourself comes only as an earned release.")
    return said + "\nA health need never waits: Chaster's own emergency unlock is always yours."


def rule_answer(topic: str, facts: RuleFacts) -> str:
    if topic == "release":
        return ("You earn it. Every clean day builds toward a release token: answer your check-ins, do your tasks and keep your word. Verified tasks and workouts "
                "build it faster; a day with a broken rule adds nothing. Once you have a token, I choose the moment, tell you, and open your lock for "
                f"{facts.release_hours} hours. I don't say in advance when, or how far along you are.")
    if topic == "hygiene":
        return hygiene_answer(facts)
    if topic == "chaster_tasks":
        how = ("Telling me here that it's done counts, and so does marking it done there; one of them is enough." if not facts.photos else
               "Send its photo there, with Chaster's code; that's how it counts.")
        return f"Yes: every task I give you, workouts too, is also in Chaster's Tasks section. {how}"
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
    return (f"{TRUST_WORDS} Answered check-ins and finished tasks build it too; misses and excuses cost it. More Trust means fewer check-ins and more freedom.")


# D208 (owner, 2026-12-14: "yes, use that wording"): the score exists and is kept hidden; never deny it
TRUST_WORDS = "I keep a score of how much I can trust you, but I don't show it. Telling the truth and owning up raise it."
