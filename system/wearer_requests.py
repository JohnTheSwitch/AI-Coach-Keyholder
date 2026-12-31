"""
system/wearer_requests.py

D161 (live, 2026-12-10): another wearer writes "Yes Sir, erotic tasks on please", "can I have a task?", "I'm back" or "red", not the exact command,
and the model answered something friendly that did nothing. These are the readers for such everyday requests: pure text, no database, no model.

- `switch_request`: turning one of their features on or off, politely and in any usual word order;
- `wants_a_task`, `wants_to_stop`, `says_back`, `safeword`: whole messages only, so talking about a task or a break stays a conversation;
- `alone_from_words`: "home alone until 3", "on my own on weekdays from 9 to 3";
- `work_hours_from_words`: "I work from 8 to 4".

Wired for other wearers only (system/wearer_everyday.py); the owner's commands are unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from features.service import FEATURES
from infrastructure.text import plain_text
from schedule_settings.alone import CLOCK, DAY_NAMES, Hours, read_hours

__all__ = ["offers_time_for_a_task", "switch_request", "wants_a_task", "wants_to_stop", "says_back", "safeword", "alone_from_words", "work_hours_from_words", "hours_alone",
           "says_done", "says_not_alone", "never_again", "AloneWords", "says_unwell", "says_no_time", "explains"]

_POLITE = (r"(?:yes|yeah|yep|ok|okay|sure|alright|of course|please|pls|sir|mistress|miss|madam|ma'?am|master|coach|hi|hello|hey|thank you|thanks|and|so|then|"
           r"well|now|good (?:morning|afternoon|evening)|for me|if i may|if you (?:don't|do not) mind|i think|too|as well|again|today|for now|for a while|this week|"
           r"if (?:that's|that is|it's|it is) (?:ok|okay|alright|all right|fine|possible)(?: with you)?)")
_LEAD = re.compile(rf"^(?:{_POLITE}\b[\s,.!:;-]*)+")
_TAIL = re.compile(rf"(?:[\s,.!:;-]*\b(?:{_POLITE}|i'm ready|i am ready))+$")
_EDGE = " \t\n.,!?:;'\"()*-"


def _bare(text: str) -> str:
    """The request without greetings, "please" and titles."""
    said = " ".join(plain_text(text).replace("`", "").split()).strip(_EDGE).replace("''", "")
    for _ in range(3):
        before = said
        said = _TAIL.sub("", _LEAD.sub("", said)).strip(_EDGE)
        if said == before:
            break
    return said


def _whole(pattern: re.Pattern, text: str, limit: int = 120) -> bool:
    return isinstance(text, str) and len(text) <= limit and pattern.fullmatch(_bare(text)) is not None


def _clauses(text: str, limit: int = 400) -> list[str]:
    """D164 (a wearer's feedback, 2026-12-10): the parts of a message, so "The task is finished Sir, I loved it" counts like "The task is finished"."""
    if not isinstance(text, str) or len(text) > limit:
        return []
    return [said for part in re.split(r"[.!?\n;,]+|\s[-\u2013\u2014]\s|\u2014", plain_text(text)) if (said := _bare(part))]


# ---------------------------------------------------------------- "done" (D162: a task that needs no photo)

_DONE_WORD = r"(?:done|finished|completed|complete)"
_TASK_WORD = r"(?:(?:my|the|your|today's|this|that) )?(?:(?:erotic|daily|obedience) )?task"
_DONE_TAIL = (r"(?: (?:you (?:gave|set|sent|ordered) me|you asked (?:me )?for|for you|for today|today|already|as (?:ordered|told|instructed|you (?:said|asked|ordered))|"
              r"like you (?:said|asked|told me(?: to)?)))*")
# D191 (live, 2026-12-11: a plain "done with my workout" on a training day got a numbered "Have you done your task?"): a workout's own words, when the task out is one.
_WORKOUT_WORD = (r"(?:(?:my|the|your|today's|this|that) )?(?:(?:lower|upper)[ -]body (?:\w+ )?|leg |legs |full |short )?"
                 r"(?:workout|work-?out|exercises?|training(?: session)?|session|leg day|lower body \w|upper body)(?: task)?")      # D201: "my exercise task"


# D198 (live, 2026-12-12: a wearer named the day after the workout, was asked again whether it was done, and the session was skipped as missed): the day may follow.
_FOR_THE_DAY = r"(?: for(?: the day| today| tonight| this evening| this morning)?)?"     # "today" alone may already be cut off as a tail
_DONE_TAIL_DAY = r"(?: for (?:the day|tonight|this evening|this morning))?"                 # D201: "I have finished my exercise task for the day"


# D314 (live, 2026-12-28): "All done and cleaned up" was answered with "is it done?".
_AND_TIDY = r"(?: and (?:all |everything(?:'s| is)? |i'm )?(?:cleaned up|clean|tidied up|dressed|put away|washed up))*"


def _done_pattern(task: str) -> re.Pattern:
    return re.compile(rf"(?:(?:all |it's |it is |i'm |i am |that's |that is )?(?:all )?{_DONE_WORD}(?: with (?:it|{task}){_FOR_THE_DAY})?(?: (?:it|{task}))?"
                      rf"|{task}{_FOR_THE_DAY}(?: is|'s| has been| was| are| have been| were)? (?:now |all )?{_DONE_WORD}"
                      rf"|i(?:'ve| have)? (?:just |now |already )*(?:did|done|finished|completed) (?:it|everything|{task}|(?:just |exactly )?(?:what|as) you (?:asked|told me|ordered|said|wanted)(?: me)?(?: to(?: do)?)?)" + _DONE_TAIL + _DONE_TAIL_DAY + ")" + _AND_TIDY)


_DONE = _done_pattern(_TASK_WORD)          # (D201: the day may close it too, see _done_pattern)
_DONE_WORKOUT = _done_pattern(rf"(?:{_TASK_WORD}|{_WORKOUT_WORD})")
_DONE_IN_PASSING = re.compile(rf"(?:all )?{_DONE_WORD}|.*\btask\b.*|.*\byou (?:asked|told me|ordered|said|wanted)\b.*")
_DONE_IN_PASSING_WORKOUT = re.compile(rf"(?:all )?{_DONE_WORD}|.*\b(?:task|workout|work-?out|exercises?|training|session|leg day)\b.*|.*\byou (?:asked|told me|ordered|said|wanted)\b.*")


def says_done(text: str, *, workout: bool = False) -> bool:
    """The message says that the task is done ("Done, Sir", "I've finished my task, it was great"). Only meant while a task is out. Beside other
    words it has to name the task or stand alone as "Done": "I'm done, I need a coffee" is talk. `workout`: the task out is a training session, so
    "I'm done with my workout" names it too (D191)."""
    done, passing = (_DONE_WORKOUT, _DONE_IN_PASSING_WORKOUT) if workout else (_DONE, _DONE_IN_PASSING)
    if _whole(done, text):
        return True
    said = _clauses(text)
    return any(done.fullmatch(part) is not None and passing.fullmatch(part) is not None for part in said)


# ---------------------------------------------------------------- hurt, ill, no time, and what happened (D174)

_ILL = r"(?:sick(?! (?:of|to))|ill|unwell|injured|hurt|in pain|feverish|dizzy|nauseous|under the weather|coming down with)"
_VERY = r"(?:really |a bit |a little |so |too |very |pretty |quite |still |kind of )*"
_UNWELL = re.compile(
    rf"\b(?:my|the) (?:\w+ ){{1,3}}?(?:hurts?|aches?|(?:is|are) {_VERY}(?:sore|hurting|aching|swollen|killing me|injured|numb|acting up|painful))\b"
    rf"|\bi(?:'m| am) {_VERY}(?:feeling {_VERY})?{_ILL}\b|\bi feel {_VERY}(?:sick(?! of)|ill|unwell|awful|terrible|dizzy|nauseous)\b"
    r"|\b(?:don't|do not|not) (?:feel|feeling) (?:\w+ )?(?:well|good)\b"
    r"|\bi(?:'ve| have)(?: got)? (?:a |an |the |some )?(?:bad |terrible |nasty |high )?(?:fever|flu|cold|migraine|headache|stomach (?:bug|ache)|injury|cramps?|pains?)\b"
    r"|\bi (?:just )?(?:pulled|tore|strained|sprained|twisted|hurt|injured)(?: \w+)? (?:my|a)\b|\bpain in my\b")
_WELL = re.compile(r"\b(?:nothing|doesn't|does not|didn't|did not|isn't|is not|aren't|no longer|never|no)(?: \w+){0,2} (?:hurts?|hurting|sore|pains?|injured|sick|ill)\b"
                   r"|\b(?:if|when|used to|years ago|yesterday|last (?:night|week|month|year)|was|were|on (?:mon|tues|wednes|thurs|fri|satur|sun)day)\b")


def says_unwell(text: str) -> bool:
    """They are hurt or ill now ("my knee hurts, can I skip the workout?", "I'm sick today"). Only meant on a training day."""
    if not isinstance(text, str) or len(text) > 400:
        return False
    return any(_UNWELL.search(part) is not None and _WELL.search(part) is None for part in re.split(r"[.!?\n;]+", " ".join(plain_text(text).split(" "))))


_NO_TIME = re.compile(
    r"\b(?:(?:don't|do not|won't|will not|haven't) (?:really )?(?:have|got)(?: got)? (?:any |enough |the )?time|no time|too busy|busy (?:day|today|all day)|"
    r"can(?:'t|not| not) (?:really )?(?:make it|do it|do (?:the|my|today's) (?:workout|session|training|exercises?)|work ?out|train|exercise)|"
    r"skip (?:the|my|today's|this|today) ?(?:workout|session|training|exercises?)?|(?:move|postpone|push) (?:the|my|today's) (?:workout|session|training)|"
    r"(?:workout|session|training)\b.{0,30}\b(?:tomorrow|another day|some other (?:day|time)) (?:instead|please|ok|okay)|"
    # Live, 2026-12-25: asked in other words, the request was read as "stop all workouts" and asked about again and again.
    r"(?:exempt|excused|excuse me) from (?:(?:having to )?(?:do(?:ing)? )?)?(?:my|the|today's|this) (?:\w+ )?(?:workout|session|training|exercise)|"
    r"(?:workout|session|training|exercise)(?: task)? (?:to be )?(?:exempt(?:ed)?|excused)|"
    r"(?:workouts?|training|exercises?)\b.{0,40}\bjust (?:for )?today)\b")


def says_no_time(text: str) -> bool:
    """There is no room for the workout today. Only meant while a session is open."""
    return isinstance(text, str) and len(text) <= 400 and _NO_TIME.search(" ".join(plain_text(text).split())) is not None


_EXPLAINS = re.compile(
    r"\b(?:sorry|apologi[sz]e|my (?:bad|fault)|i (?:just |completely |totally )?(?:forgot|missed|overslept)|fell asleep|ran out of time|couldn't|could not|"
    r"(?:didn't|did not) (?:have|get|manage|do|see|make|find|finish)|wasn't able|had to|something came up|no time|got (?:held up|stuck|sick|called)|"
    rf"was {_VERY}(?:busy|sick|ill|tired|asleep|away|exhausted|hurting|in pain|at (?:work|the hospital|the doctor)))\b")


def explains(text: str) -> bool:
    """They say why something didn't happen ("Sorry, I forgot, work was crazy"). Only meant while a question about it is open; they are asked whether it is the answer."""
    if not isinstance(text, str) or len(text) > 1500 or text.rstrip().endswith("?"):
        return False
    return _EXPLAINS.search(" ".join(plain_text(text).split())) is not None


_SESSION_DONE = re.compile(rf"(?<!not )(?<!almost )(?<!nearly )(?<!half )\b(?:{_DONE_WORD}|that's it|that was it|i did (?:it|them|all|everything|my (?:workout|session|training)))\b")


def says_session_done(text: str) -> bool:
    """D172: beside the sets they name, they say the training session is over ("Done. Push-ups 10, 9, 8")."""
    return isinstance(text, str) and _SESSION_DONE.search(" ".join(plain_text(text).split())) is not None


_PLAN_YES = re.compile(r"\b(?:start (?:with )?(?:it|the plan|the training plan|with the plan)|i (?:approve|accept) (?:it|the (?:training )?plan)|approve the (?:training )?plan|yes,? to the (?:training )?plan|"
                       r"(?:the |this |that )?(?:training )?plan (?:is|looks|sounds|seems) (?:really |very |so )?(?:good|great|fine|perfect|ok|okay|right|amazing|doable)|(?:i )?(?:like|love) the (?:training )?plan|let's (?:do|start) (?:it|the plan))\b")
_PLAN_BUT = re.compile(r"\b(?:but|except|however|could (?:you|we)|can (?:you|we)|change|different|instead|too (?:much|long|hard|many|easy)|rather|not)\b")
_PLAN_NO = re.compile(r"\b(?:i don't want (?:the|this|that|a) (?:training )?plan|no (?:training )?plan (?:for me|please))\b")
_ABOUT_PLAN = re.compile(r"\b(?:training )?plan\b")


def about_the_plan(text: str) -> str | None:
    """D172: what a message says about the training plan that waits for their answer: plan_yes, plan_change, plan_no, or None."""
    if not isinstance(text, str) or len(text) > 400:
        return None
    folded = " ".join(plain_text(text).split())
    if _PLAN_NO.search(folded) is not None:
        return "plan_no"
    if _PLAN_BUT.search(folded) is not None:
        return "plan_change" if _ABOUT_PLAN.search(folded) is not None else None
    return "plan_yes" if _PLAN_YES.search(folded) is not None else None


_NEVER_AGAIN = re.compile(r"\b(?:don't|do not|never|please don't|stop)\b[^.!?]{0,30}\b(?:give|giving|send|sending|set|setting)\b[^.!?]{0,20}\b(?:it|that|this|that one|this one|those|that task|this task|"
                          r"that kind of task|this kind of task)\b[^.!?]{0,20}\b(?:again|any ?more)\b|\bnever (?:that|this) (?:one|task) again\b|\bnot that (?:one|task) again\b")


def never_again(text: str) -> bool:
    """They never want the task they had to come back ("please don't give me that one again")."""
    return isinstance(text, str) and len(text) <= 300 and _NEVER_AGAIN.search(plain_text(text)) is not None


# ---------------------------------------------------------------- somebody is home (D163)

_COMPANY = re.compile(r"\bi(?:'m| am) (?:not|no longer) alone\b|\b(?:someone|somebody|(?:my|our) (?:\w+ )?\w+)(?:'s| is| has| just| are| have)?(?: just| already| now)* "
                      r"(?:at home|home|back|here|around|visiting|arrived|came (?:home|back|over)|come (?:home|back)|got (?:home|back|here)|walked in)\b|\bi(?:'ve| have)(?: got)? (?:visitors|guests|company(?=$|[.,;!?]| (?:now|right now|over|here|today|at the moment|so|and|until|till))|people over|friends over|family over)\b")
_NOT_NOW = re.compile(r"\b(?:at \d|around \d|until|till|when|if|later|tomorrow|tonight|soon|yesterday|usually|always|on (?:mon|tues|wednes|thurs|fri|satur|sun)days?|wish)\b")


def says_not_alone(text: str) -> bool:
    """A short message that somebody is home now ("My sister just got home", "I'm not alone anymore"). Only meant while a task is asked or out."""
    if not isinstance(text, str) or len(text) > 160 or text.rstrip().endswith("?"):
        return False
    low = plain_text(text)
    return _COMPANY.search(low) is not None and _NOT_NOW.search(low) is None


# ---------------------------------------------------------------- a feature on or off

_WORDS = {words: words for _key, (words, _about) in FEATURES.items()}
_WORDS |= {w: "erotic tasks" for w in ("tasks", "task", "daily tasks", "daily task", "erotic task", "kinky tasks", "kink tasks", "daily erotic tasks", "daily erotic task")}
_WORDS |= {w: "workouts" for w in ("workout", "workout tasks", "training", "training plan")}
_WORDS |= {"protocol": "program", "year program": "program", "reminders for duolingo": "duolingo", "morning reports": "morning report", "taskboard": "task board", "temptation": "temptations"}
_F = r"(?:(?:the|my|your|some|these|those|with|with the) )*(?P<f>" + "|".join(sorted((re.escape(w) for w in _WORDS), key=len, reverse=True)) + ")"
_ASK = (r"(?:(?:can|could|will|would) (?:you|we|i)(?: please)? |let's |let us |i(?:'d| would) (?:like|love)(?: you)? to |i want(?: you)? to |i'm ready to |i am ready to |"
        r"may i |go ahead and |please |you (?:can|may) )?")
_ON = tuple(re.compile(_ASK + p) for p in (
    rf"{_F} on", rf"(?:turn|switch|put) on {_F}", rf"(?:turn|switch|put) {_F} (?:back )?on", rf"(?:start|begin|activate|enable|resume|try)(?: with| doing)? {_F}", rf"(?:do|have) {_F}",
    rf"(?:i'm |i am )?ready for {_F}", rf"i (?:want|accept|would like|would love) {_F}", rf"i'd (?:like|love) {_F}", rf"bring on {_F}",
    rf"(?:i want|i'd like|i would like|i need) {_F} on"))
_OFF = tuple(re.compile(_ASK + p) for p in (
    rf"{_F} off", rf"(?:turn|switch|put) off {_F}", rf"(?:turn|switch|put) {_F} off", rf"(?:stop|disable|deactivate|end|pause|suspend)(?: doing)? {_F}", rf"no more {_F}",
    rf"(?:i want|i'd like|i would like|i need) {_F} off"))


# "I was saying that I'm ready for tasks from you" (live, 2026-12-10): a wish to start, wherever it stands in the sentence.
_READY = re.compile(r"(?P<before>(?:\S+ ){0,4})\b(?:i'm|i am|im) (?:now |so |very |more than |all |really )*ready for (?:(?:the|my|your|some|any|more) )*"
                    r"(?P<f>erotic tasks?|daily tasks?|(?:daily )?erotic tasks?|tasks|workouts?|temptations)\b")
_NOT_YET = re.compile(r"\b(?:not|when|once|until|if|whether|don't|think|soon|almost|unsure|sure)\b")


def switch_request(text: str) -> tuple[str, str] | None:
    """(the feature's own words, "on" | "off") when a whole clause of the message asks for it; None otherwise."""
    if not isinstance(text, str) or len(text) > 400:
        return None
    folded = plain_text(text)
    for clause in [folded, *re.split(r"[.!\n;,]+", folded)]:
        said = _bare(clause)
        for patterns, verb in ((_ON, "on"), (_OFF, "off")):
            for p in patterns:
                m = p.fullmatch(said)
                if m is not None:
                    if m.group("f") in ("task", "daily task", "erotic task", "kinky task") and " on" not in f" {said}" and " off" not in f" {said}":
                        continue                                    # "I want a task" asks for one task, see wants_a_task
                    return _WORDS[m.group("f")], verb
    ready = _READY.search(" ".join(folded.split()))
    if ready is not None and _NOT_YET.search(ready.group("before")) is None and "?" not in folded:
        return _WORDS[ready.group("f")], "on"
    return None


# ---------------------------------------------------------------- whole messages

_A_TASK = r"(?:a|an|another|one|my|the|some|today's|my next|the next|an extra|a new)(?: more)?(?: (?:new|erotic|daily|extra|other|kinky|fun|small|first|next))* tasks?"
_WHEN = r"(?: (?:now|today|tonight|right now|at once|this morning|this evening))?"
_WANTS_TASK = re.compile(
    rf"(?:(?:can|could|may|might) i (?:please )?(?:have|get|do|receive) {_A_TASK}|(?:(?:can|could|will|would) you |(?:are|would|will) you (?:be )?(?:able|willing|ready) to )?(?:please )?(?:give|send|assign|set) (?:me )?{_A_TASK}|"
    rf"i(?:'d| would) (?:like|love) {_A_TASK}|i (?:want|need) {_A_TASK}|(?:do you have|have you got|is there|any) (?:a |any )?tasks?(?: for me)?|"
    rf"(?:i'm |i am )?ready for {_A_TASK}|got a task for me|"
    rf"(?:do you have|have you got|is there|got) (?:something|anything)(?: else| more| new)? (?:for me(?: to do)?|to do(?: for me)?)){_WHEN}")
_STOPS = re.compile(
    r"(?:i (?:want|would like|wish) to |i'd like to |how (?:do|can|could) i |can i |may i |let me )(?:quit|leave|stop|cancel|end|get out of)"
    r"(?: (?:this|it|that|everything|all(?: of)? (?:this|it)|it all|now|the (?:bot|program|programme|arrangement|agreement|membership|whole thing)|my membership|completely|"
    r"altogether|doing this|being locked))*|i quit|i'm out|i am out|i'm done with (?:this|it all|everything)|i don't want (?:this|to do this) any ?more|i no longer want (?:this|to do this)")
_BACK = re.compile(
    r"(?:i'm|i am|im) (?:back(?: home| now)?|home(?: again| now)?|(?:all )?(?:locked|caged)(?: back)?(?: up)?(?: in)?(?: again| now)?|relocked|back (?:in|locked)(?: (?:the|my) (?:cage|device|lock|belt))?)"
    r"|i(?:'ve| have)?(?: just)? (?:relocked|re-locked|locked|put)(?: (?:it|myself|my (?:cage|device|lock|belt)|the (?:cage|device|lock|belt)))?(?: back)?(?: (?:up|on|in))?(?: again| now)?(?: in chaster)?"
    r"|back|relocked|locked again|(?:all )?locked (?:back )?up(?: again)?|the (?:cage|device|belt) is (?:back )?on(?: again)?|it's (?:back )?on again")
_SAFEWORD = re.compile(r"(?:(?:red|safe ?word|stop now|stop everything)[\s,.!]*)+|(?:i'm |i am )?(?:using|calling|saying) (?:my |the |a )?safe ?word|i safe ?word(?:ed)?|my safe ?word|i call red")


# D294 (live, 2026-12-24): "You have a task for me?" (`_bare` takes "for me" off, and "you have a task" alone is no request).
_YOU_HAVE_ONE = re.compile(r"(?:^|[.!?,;]\s*)(?:so |and |do )?you(?: have|'ve got|'ve| got) (?:a |any |another )?tasks? for me\b[^.!?]{0,20}\?", re.IGNORECASE)


def wants_a_task(text: str) -> bool:
    if isinstance(text, str) and len(text) <= 120 and _YOU_HAVE_ONE.search(plain_text(text)) is not None:
        return True
    return any(_WANTS_TASK.fullmatch(said) is not None for said in _clauses(text))


# D271: "I want more tasks", "the tasks feel too easy".
_MORE_TASKS = re.compile(r"\b(?:give|send|assign|set|get|have|want|need|like|love|take|handle|do|for|about)\b(?: \w+){0,3} (?:more|extra|additional)(?: \w+){0,2} tasks\b"
                         r"|^(?:more|extra) tasks\b|\btasks more often\b")
_LIGHT_TASKS = re.compile(r"\btasks?\b(?: \w+){0,6} (?:light|easy)\b|\b(?:can|could)(?: \w+){0,2} do more\b.*\btasks?\b|\btasks?\b.*\b(?:can|could)(?: \w+){0,2} do more\b")
_NOT_MORE = re.compile(r"\b(?:not|no|never|less|fewer|without|too (?:many|much|hard)|enough|work|boss|\w+n't|dont|cant|wont|why|if (?:i|you) (?:had|gave|give)|(?:to|my) (?:others|subs?))\b")


# D311 (live, 2026-12-28): "you can give me a task today, as long as it's before five" inside a longer answer to a check-in.
_OFFERS = re.compile(r"\byou (?:can|could|may) (?:also |even |always )?(?:give|send|assign|set) me (?P<what>(?:[\w'-]+ ){0,4}?tasks?)\b"
                     r"|\bi(?:'ll| will)? (?:have|'ve got|got) (?:some |the |enough |plenty of )?time for (?P<what2>(?:[\w'-]+ ){0,3}?tasks?)\b")
_NO_OFFER = re.compile(r"\b(?:not|never|\w+n't|if|unless|tomorrow|yesterday|wish)\b|\b(?:exercise|workout|training|work|house|chore)\s+tasks?$")


def offers_time_for_a_task(text: str, here: datetime, *, day_start: time = time(7, 0)) -> Hours | None:
    """They offer to do a task today until a time they name: the hours from now until then. None without a time, or for exercise only."""
    if not isinstance(text, str) or len(text) > 1500:
        return None
    today = (here.date().isoformat(),)
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", " ".join(plain_text(text).split())):
        if sentence.rstrip().endswith("?"):
            continue
        for m in _OFFERS.finditer(sentence):
            what = m.group("what") or m.group("what2")
            if _NO_OFFER.search(sentence[:m.start()]) or _NO_OFFER.search(what) or re.search(r"\b(?:tomorrow|next week)\b", sentence):
                continue
            hours = _hours_in(sentence[m.end():], here, today, day_start)
            if hours is not None:
                return hours
    return None


def wants_more_tasks(text: str) -> bool:
    """They ask for more tasks in general, not for one now."""
    return any(_MORE_TASKS.search(said) and not _NOT_MORE.search(said) for said in _clauses(text))


def finds_tasks_light(text: str) -> bool:
    """They say their tasks are light, or that they could do more: only ever a reason to offer an optional one."""
    folded = " ".join(plain_text(text or "").split()) if isinstance(text, str) and len(text) <= 400 else ""
    return any(_LIGHT_TASKS.search(said) and not _NOT_MORE.search(said) for said in _clauses(folded))


def wants_to_stop(text: str) -> bool:
    """Leaving, or ending all of it; "I want to stop" alone counts too."""
    return _whole(_STOPS, text)


def says_back(text: str) -> bool:
    """Only meaningful while their lock is open (the caller checks)."""
    if _whole(_BACK, text):
        return True
    return any(_BACK.fullmatch(said) is not None and re.search(r"lock|cage|device|belt", said) is not None for said in _clauses(text))      # "I'm home" alone in a
                                                                                                                                          # longer message is talk


def safeword(text: str) -> bool:
    return _whole(_SAFEWORD, text, 60)


# ---------------------------------------------------------------- when they are alone

_ALONE = re.compile(r"\b(?:home alone|alone|(?:on|by) my ?(?:own|self)|the (?:house|flat|place|apartment|home) (?:is )?(?:all )?(?:to|for) myself|"
                    r"(?:nobody|no one|no-one)(?: else)?(?:'s| is| will be) (?:home|here|around|in))\b")
_NOT_ALONE = re.compile(r"\b(?:not|never|isn't|won't|can't|wasn't|don't|was|were|had|yesterday|last (?:night|week)|if|when(?:ever)?|wish|hate|hated|leave|let|feel\w*|lonely|sleep\w*|live|"
                        r"living|travel\w*|train\w*|unless|until)\b[^.,;]{0,18}$")
_RANGE = re.compile(rf"(?:\b(?:from|between)\s+)?(?:about |around )?(?P<a>{CLOCK})\s*(?:-|–|\bto\b|\buntil\b|\btill?\b|\band\b)\s*(?:about |around )?(?P<b>{CLOCK})")
_UNTIL = re.compile(rf"\b(?:until|till?|before|up to)\b(?P<how>[^.;!?\n]{{0,60}}?)(?P<b>{CLOCK})")
_HALF = re.compile(r"\s*(in the morning|in the afternoon|in the evening|at night)\b")
_WORK = re.compile(rf"\bi(?:'m| am)?(?: (?:usually|normally|always|typically|mostly))? work(?:ing)?(?: from)? (?P<a>{CLOCK})\s*(?:-|–|\bto\b|\buntil\b|\btill?\b)\s*(?P<b>{CLOCK})")
_WEEKDAYS = re.compile(r"\b(?:week ?days|mon(?:day)?\s*(?:-|–|to|through|till?|until)\s*fri(?:day)?|during the week|work(?:ing)? ?days)\b")
_EVERY_DAY = re.compile(r"\b(?:every ?day|daily|each day|all week)\b")
_USUALLY = re.compile(r"\b(?:usually|normally|typically|generally|most days|always|as a rule)\b")
_DAY = re.compile(r"\b(" + "|".join(n.lower() for n in DAY_NAMES) + r"|mon|tues?|wed|thurs?|fri|sat|sun)(s?)\b")
_NUMBER = {n.lower()[:3]: i for i, n in enumerate(DAY_NAMES)}


@dataclass(frozen=True)
class AloneWords:
    days: tuple[str, ...]                       # '0'..'6' or ISO dates, as schedule_settings.alone keeps them
    hours: Hours
    weekly: bool


def _days(sentence: str, here: datetime) -> tuple[tuple[str, ...], bool]:
    """(day keys, whether they repeat every week)"""
    if _EVERY_DAY.search(sentence) is not None:
        return tuple(str(d) for d in range(7)), True
    if _WEEKDAYS.search(sentence) is not None:
        return ("0", "1", "2", "3", "4"), True
    named = [(m.group(1), bool(m.group(2))) for m in _DAY.finditer(sentence)]
    usually = _USUALLY.search(sentence) is not None or re.search(r"\b(?:every|each|on all)\b", sentence) is not None
    if named:
        numbers = list(dict.fromkeys(_NUMBER[n[:3]] for n, _s in named))
        if usually or any(plural for _n, plural in named):
            return tuple(str(d) for d in sorted(numbers)), True
        return tuple((here.date() + timedelta(days=(d - here.weekday()) % 7)).isoformat() for d in numbers), False
    if "tomorrow" in sentence:
        return ((here.date() + timedelta(days=1)).isoformat(),), False
    if usually and "today" not in sentence:
        return ("0", "1", "2", "3", "4"), True
    return (here.date().isoformat(),), False


def _hours_in(sentence: str, here: datetime, days: tuple[str, ...], day_start: time) -> Hours | None:
    today_only = days == (here.date().isoformat(),)
    now = here.time().replace(second=0, microsecond=0, tzinfo=None) if today_only else None
    m = _RANGE.search(sentence) or _UNTIL.search(sentence)
    if m is None:
        return None
    half = _HALF.match(sentence, m.end())
    end = m.group("b") + ("" if half is None or re.search(r"[a-z]", m.group("b")) is not None else "am" if half.group(1) == "in the morning" else "pm")
    hours = read_hours(m.groupdict().get("a"), end, now=now, day_start=day_start)
    return None if hours is None or (now is not None and hours[1] <= now) else hours


def hours_alone(text: str, here: datetime, *, day_start: time = time(7, 0)) -> AloneWords | None:
    """The hours in a text that is known to be about being alone ("weekdays 9 to 3", the answer to the question)."""
    if not isinstance(text, str) or len(text) > 1500:
        return None
    sentence = " ".join(plain_text(text).split())
    days, weekly = _days(sentence, here)
    hours = _hours_in(sentence, here, days, day_start)
    return None if hours is None else AloneWords(days, hours, weekly)


def alone_from_words(text: str, here: datetime, *, day_start: time = time(7, 0)) -> AloneWords | None:
    """When they say they are alone, from the first sentence that names both being alone and a time; `here` is their local time."""
    if not isinstance(text, str) or len(text) > 2500:
        return None
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", plain_text(text)):
        if sentence.rstrip().endswith("?"):
            continue
        sentence = _WORK.sub(" ", sentence)                              # "I work from 8 to 5 but I'm home alone until 3"
        m = _ALONE.search(sentence)
        if m is None or _NOT_ALONE.search(sentence[:m.start()]) is not None:
            continue
        days, weekly = _days(sentence, here)
        hours = _hours_in(sentence[m.start():], here, days, day_start) or _hours_in(sentence[:m.start()], here, days, day_start)
        if hours is not None:
            return AloneWords(days, hours, weekly)
    return None


# ---------------------------------------------------------------- their work hours

_ONE_DAY = re.compile(r"\b(?:today|tomorrow|tonight|this (?:week|month|weekend)|next week|on (?:mon|tues|wednes|thurs|fri|satur|sun)day\w*|yesterday|used to)\b")


def work_hours_from_words(text: str) -> Hours | None:
    """"I work from 8 to 4" as a standing thing; None when it is about one day or not certain."""
    if not isinstance(text, str) or len(text) > 2500:
        return None
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", plain_text(text)):
        m = _WORK.search(sentence)
        if m is not None and _ONE_DAY.search(sentence) is None and not sentence.rstrip().endswith("?"):
            return read_hours(m.group("a"), m.group("b"))
    return None
