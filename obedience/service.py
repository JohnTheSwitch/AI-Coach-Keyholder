"""
obedience/service.py

Daily obedience tasks (owner, 2026-11-14; work queue Q4b; migration 069): "a strict keyholder that would make me an obedient slave".

One task a day at a random moment in free time (never quiet hours or work hours), from a closed catalogue (`CATALOG`) that uses only the gear
the owner listed: metal plugs, the vibrating plug, two suction-cup dildos, two ropes, cuffs. No workout tasks (owner, 2026-11-17: erotic only;
the gym training plan is separate). It is shown as a Chaster task: a photo with Chaster's code, judged by the community. The photo shows what the text names and only that:
never his face or anything he could be recognised by.

  plan     on the day's first pass in free time, a random moment later that day is chosen (none left: no task that day)
  start    at that moment, when Chaster's one task slot is free (a spot check goes first), the task is assigned; PHOTO_DEADLINE to submit;
           the DM gets the task with one button: "I can't now (health or safety)"
  poll     verified -> passed; rejected, or nothing in time -> failed: the wearer is asked to explain (infractions path, the same judge);
           unexplained = OBEDIENCE_TASK_MISSED, a Warning-level incident (Trust and 20 lines)
  button   "I can't now (health or safety)" -> cancelled, no consequence (a stated need is believed, philosophy 3.9)

Plug ladder (owner, 2026-11-14: "Yes" to training up to his Wolf Rimfire S): about one erotic day in three is a plug task on the ladder
`PLUG_LADDER`, sizes from the shop pages. He moves up one rung only after LADDER_STEP verified wears on the current one, and only to a plug
he owns (`owned`); wearing time grows with each verified wear at a rung. Pain ends it with no consequence.

No task during a wear exemption (owner, 2026-11-14): nothing is planned or started while one is in force, and an open task is cancelled
without consequence when one begins.

Never: during a vacation, while the runtime is halted, or when the slot stays taken until the free time ends (the day is then skipped, no
consequence). Never anything public or outdoors, never strong pain; restraints only ones he can free himself from; times are capped.
"""

from __future__ import annotations

import logging
import math
import random
import re
import uuid
from dataclasses import dataclass, replace as _replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable

from application.models import ActionSpec, OutgoingMessage
from infrastructure.text import typed
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction
from obedience.naming import task_name

from infrastructure.pass_errors import log_pass_failure, log_fallback

logger = logging.getLogger("ai_coach_keyholder.obedience")

__all__ = ["ObedienceTasks", "Ports", "get_verified_training", "get_training_outcomes", "get_plans_days", "get_task_keys", "is_plans_mention", "PLANS_LABEL", "plan_extra_task", "credit_training", "CLAUDE_CREDITABLE", "plan_board_task", "BUSY", "BACKGROUND_KEYS", "CLAUDE_SLOT", "CLAUDE_KEY", "get_obedience_state", "CATALOG", "Task", "PHOTO_DEADLINE", "WORKOUT_SHARE", "GEAR", "DEFAULT_OWNED", "ALL_GEAR"]

PHOTO_DEADLINE = timedelta(minutes=60)
# Owner, 2026-11-29 11:35: "I know that in an emergency it will unlock me, I just don't need to be tempted." The task cards carry no
# "I can't now (health or safety)" button any more. A health or safety need still never counts: stopping is always allowed (the card says
# so), and a task that fails gets the infraction question, whose "It was a health or safety need" button ends it with no consequence. The
# `cannot` action still works for cards sent before.
HEALTH_AFTERWARDS = True
# Owner, 2026-11-29: "the system shouldn't clash with social and especially romantic life". "I have plans" (a date, friends, family) takes
# the day's task off with no consequence: no incident, not "avoided", and the day is a paused day (streak kept, no token). An erotic task
# comes back on his next day (PLANS_CARRY_DAYS at most); a workout simply waits in the plan. No limit; the weekly review shows each use.
# Owner, 2026-11-29 11:18: not on the task card ("It leads me to use it"): offered only when he mentions plans himself.
PLANS_LABEL = "I have plans (date, friends)"
PLANS_CARRY_DAYS = 7
# Live, 2026-12-21: "today counts as a paused day (your streak stays)" was promised after two check-ins of that day had been missed, and the
# day was not clean at midnight. The promise names its condition, and a day already spoiled gets SPOILED_DAY instead (`day_spoiled`).
PAUSED_DAY = "today counts as a paused day (your streak stays, no token) unless something else is missed today"
SPOILED_DAY = ("today still won't be a clean day, because something else already went wrong (a missed check-in, for example), so your streak "
               "doesn't stay")
PLANS_DONE = f"Enjoy it. No consequence: the task comes off, {PAUSED_DAY}, and the task comes back on another day."
# D114 (owner, 2026-12-05, "Plans move it"): a full training session is not dropped for plans; it moves (training.service, make-ups).
PLANS_DONE_TRAINING = (f"Enjoy it. No consequence: {PAUSED_DAY}, and the workout moves to your next free day. It keeps moving until it's "
                       "done, for up to a week.")
# Owner, 2026-12-06 ("when I move a training because of plans, I want it to remind me the last day I can do it before I would get a not clean
# day and that works for other things making that day not clean as well"; chose "Bot picks the day, names it"): whatever moves says the day it
# lands on, and that day brings one reminder MOVED_REMIND_BEFORE its deadline.
MOVED_REMIND_BEFORE = timedelta(hours=3)
MOVED_REMIND_AFTER_START = timedelta(hours=1)        # not right on top of the task's own message


def _day_name(d: date) -> str:
    return f"{d:%A} {d.day} {d:%b}"


def moved_line(landing: date | None, *, erotic: bool = False) -> str:
    if erotic:
        return ("It comes back once, on your next day without a workout when you're alone. Missing it then counts as a missed task, and an "
                "unexplained one makes that day not clean.")
    if landing is None:
        return ("It comes back on your next free day within the week, unless the next session of its kind comes first. I'll say when it's "
                "there.")
    return (f"It lands on {_day_name(landing)}, due by the end of your free time that day. Missing it then counts as a missed task, and an "
            "unexplained one makes that day not clean. If plans come up that day, it moves again.")
_PLANS_WORDS = re.compile(
    r"\b(a date|on a date|my date|dating|date (?:today|tonight|later|this)|rande|going out|go out|out with|party|p[aá]rty|plans|pl[aá]ny|"
    r"oslav\w*|wedding|svatb\w*|dinner with|ve[čc]e[řr]\w* s|friends|k[aá]mar[aá]d\w*|birthday|narozenin\w*|family (?:visit|dinner)|n[aá]v[šs]t[eě]v\w*)\b",
    re.IGNORECASE)


def is_plans_mention(text: str) -> bool:
    """He mentions social plans (English or Czech): the bot offers "I have plans" for today's open task. Only an offer; a press commits."""
    return bool(_PLANS_WORDS.search(text or ""))
# D216 (live, 2026-12-16): a wearer typed "I am alone now Sir" instead of pressing "I'm alone"; the chat model answered, the task never went
# out and failed as unanswered at midnight. While the alone question is open, plain words answer it like the buttons.
_NOT_ALONE_WORDS = re.compile(
    r"\b(?:(?:i'?m|i am|im)\s+not\s+(?:\w+\s+)?alone|not\s+alone|(?:i'?m|i am|im)\s+not\s+by\s+myself|someone(?:'s| is) (?:home|here|with me)|"
    r"nejsem\s+s[aá]m[aá]?)\b", re.IGNORECASE)
_ALONE_WORDS = re.compile(
    r"\b(?:(?:i'?m|i am|im)\s+(?:now\s+|home\s+|all\s+|finally\s+)*alone|alone\s+now|(?:i'?m|i am|im)\s+(?:now\s+)?by\s+myself|"
    r"(?:nobody|no one)(?:'s| is)\s+(?:home|here)|jsem\s+(?:te[dď]\s+)?s[aá]m[aá]?)\b", re.IGNORECASE)
# Live, 2026-12-25: the whole answer was the one word; inside a longer sentence "alone" says nothing ("leave me alone").
_ONLY_ALONE = re.compile(r"\s*(?:(?:yes|yeah|yep)[,.!]?\s+)?alone(?:[,]?\s+(?:now|sir|miss|ma'?am))*\s*[.!]*\s*", re.IGNORECASE)


# Live, 2026-12-21: with the alone question open, a wearer wrote "You said that the tasks are ready now" and the chat model answered "I didn't
# say that". A message about the task (not about finishing one) gets the open question again, in code.
_ABOUT_TASK = re.compile(r"\b(?:tasks?|aufgaben?|[uú]kol\w*)\b", re.IGNORECASE)
_ASKS_TASK = re.compile(r"\b(?:ready|where|when|what|which|said|told|waiting|wait for|get my|have my|bereit|wo|wann|welche|was|kde|kdy|jak[yý])\b", re.IGNORECASE)
_TASK_FINISHED = re.compile(r"\b(?:i'?m|i am|i have|i've|i)\s+(?:\w+\s+)?(?:done|finished|completed|did)\b|\b(?:task|tasks)\s+(?:is |are )?(?:done|finished|completed)\b|"
                            r"\b(?:fertig|erledigt|hotov[oýá]?|splnil\w*)\b", re.IGNORECASE)
_OTHER_MATTER = re.compile(r"\b(?:done|finished|completed|fertig|erledigt|hotov\w*|splnil\w*|can'?t|cannot|skip|won'?t|not going to|no time|busy|late|later|move|"
                           r"sick|ill|unwell|tired|hurt\w*|pain\w*|sore|injur\w*|bleed\w*|numb\w*|yesterday\w*|tomorrow\w*|if i)\b", re.IGNORECASE)


def asks_about_task(text: str) -> bool:
    """Only a short, plain question or remark about today's task. Health, plans, refusals and finished tasks go on as usual."""
    text = (text or "").replace("\u2019", "'")
    return (len(text) <= 160 and _ABOUT_TASK.search(text) is not None and _ASKS_TASK.search(text) is not None
            and _OTHER_MATTER.search(text) is None and not is_plans_mention(text))


# Live, 2026-12-28: "yes, I'm ready now" to the open alone question went to the chat model, which answered nonsense. It says neither way, so the
# question is shown again in code.
_ONLY_READY = re.compile(r"\W*(?:(?:yes|yeah|yep|ok(?:ay)?)\W+)?(?:(?:sir|miss|ma'?am)\W+)?(?:(?:i'?m|i am)\s+)?ready(?:\s+(?:now|sir|miss|ma'?am))*\W*",
                         re.IGNORECASE)


def says_ready(text: str) -> bool:
    """A bare "I'm ready": not an answer to "are you alone", and nothing else in it."""
    return _ONLY_READY.fullmatch((text or "").replace("\u2019", "'")) is not None


def reports_task_done(text: str) -> bool:
    """A short plain "I am done with the task" (D269: caught up hours later, code's own verdict on the task answers it)."""
    text = text or ""
    return (len(text) <= 160 and "?" not in text and _ABOUT_TASK.search(text) is not None and _TASK_FINISHED.search(text) is not None
            and re.search(r"\b(?:not|can'?t|cannot|won'?t|didn'?t|never|hurt\w*|pain\w*|sick|ill)\b", text.replace("\u2019", "'"), re.IGNORECASE) is None)


def alone_in_words(text: str) -> str | None:
    """"alone", "discreet" (not alone) or None, from the wearer's own words (English or Czech)."""
    text = typed(text)
    if _NOT_ALONE_WORDS.search(text):
        return "discreet"
    return "alone" if _ALONE_WORDS.search(text) or _ONLY_ALONE.fullmatch(text) else None


# Owner, 2026-11-23: "I'll start myself and then we will continue after the restart". `run toy` or `run toy 45` in the DM starts the bot's
# session for the task he is doing now (the full task time, or the minutes he names, never more), like pressing "It's in: run it".
_RUN_TOY = re.compile(r"(run (the )?toy|run (the )?deep diver|spust hracku|spusť hračku)( (?P<min>\d{1,3})( ?(min|minutes|minut))?)?")
_EXTRA_TASK = re.compile(r"(extra (erotic )?task|ukol navic|úkol navíc)( (at|v) (?P<at>\d{1,2}:\d{2}))?")
# Owner, 2026-11-25: "If the obedience task waits for me to answer, could we make it earlier" -> `task now` brings today's task forward (only
# before it came, in free time with the photo hour inside it). On days he doesn't send it, the surprise moment stays.
_TASK_NOW = re.compile(r"(task now|today'?s task now|ukol ted|úkol teď|ukol hned|úkol hned)")
VOTE_LIMIT = timedelta(hours=12)
CLOCK_SKEW = timedelta(minutes=2)
LOST_AFTER = timedelta(minutes=3)         # D288: a message being handled right now is not a lost one
# Owner, 2026-11-17: "I don't remember approving that. I just wanted erotic tasks." The 1-in-4 workout task was Claude's own proposal (14 Nov),
# built without an answer. Obedience tasks are erotic only; his gym training plan (training:*) is separate and unchanged.
WORKOUT_SHARE = 0.0
PLAN_STEP = timedelta(minutes=15)
POSTPONE = timedelta(hours=2)            # "Someone's around": once per task (owner, 2026-11-14: he does not live alone)
# Owner, 2026-11-16 23:00: "Are you alone right now?" has no timer any more (it was 15 minutes, then the discreet version); it waits for his
# answer, quiet hours included, and is a missed task when still unanswered at midnight.
DISCRETION = "Do it in your room with the door closed, keep it quiet, and leave nothing lying around or visible afterwards."
STOP_LINE = "Stop at once if anything hurts, bleeds, goes numb or feels wrong; that never counts against you."
SAFETY = f"{STOP_LINE} Never numbing lube, never overnight."
# Live, 2026-12-07: a wardrobe board task and a leg day got "door closed ... Never numbing lube, never overnight". The erotic reminders go on
# erotic tasks only (a chore or workout never uses up the weekly full reminder); training and workouts keep the stop line.
ALONE, DISCREET = "alone", "discreet"
# D231 (owner, 2026-12-17: "a say in if I will get an erotic obedience task that I can do something else with or no, because of time"): alone
# but short of time, he gets a task he wears while doing other things. The task itself is never easier to skip: mandatory like the others.
BUSY = "busy"
# D233 (owner, 2026-12-17: "I don't think a rope harness should be in that because that takes some time to do"): only what goes on in a minute.
BACKGROUND_KEYS = ("wear_diver_long", "wear_bijou_long", "wear_collar_long", "plug_quiet")
EXAM_PASSED = "You passed your exam. Very good. +{reward} toward your next token."            # D299
SURPRISE_SHARE = 0.2                     # owner, 2026-11-15 (research a): about 1 in 5 verified tasks...
SURPRISE_REWARD = "0.05"                 # ...adds this to the token pool, unannounced until it happens
# Owner, 2026-12-02 ("Can we invent anything else to help me?" -> "Earn task on request"): the extra task he asks for (`extra task`, slot 1)
# pays this when it is verified (instead of a surprise draw). Never in a Penalty Window's first 24 hours.
EXTRA_REWARD = "0.10"
EXTRA_WINDOW_WAIT = timedelta(hours=24)
# D137 (owner, 2026-12-06: "now there aren't that many obedience tasks. I would add 2 optional ones: for Mondays and Thursdays"; chose
# "Binding once accepted" and "Like a daily task"): an optional erotic task in its own slot on those days. Skip (or no answer by midnight)
# costs nothing; once he says whether he is alone, it runs and counts like any task, and a verified one earns like the daily task.
OPTIONAL_SLOT = 3
# D224 (owner, 2026-12-17: "Take all of the rights listed"): a task Claude sets for a day, beside the day's own task, run like a board task.
CLAUDE_SLOT = 5
CLAUDE_KEY = "claude:task"
PUNISH_SLOT = 6               # D253 (owner, 2026-12-20, idea 1 trial): a punishment the keyholder chose (kneeling, corner time), one a day
PUNISH_KEY = "punishment:"
# D271 (owner, 2026-12-22): another wearer whose erotic tasks come only while they are alone gets one quiet task a day offered for behind a closed door
# on a day they aren't (DOOR_SLOT), and one more when they ask (DOOR_MORE_SLOT). They see it first; skipping or not answering costs nothing, taken
# it counts like any task. Only these: clothed or over in minutes, silent, nothing worn afterwards.
DOOR_SLOT, DOOR_MORE_SLOT = 7, 8
DOOR_SLOTS = (DOOR_SLOT, DOOR_MORE_SLOT)
DOOR_KEYS = frozenset({"kink:chastity:1", "kink:chastity:3", "kink:chastity:5", "kink:discipline:1", "kink:discipline:2", "kink:discipline:3",
                       "kink:protocol:1", "kink:protocol:3", "kink:writing:1", "kink:writing:2", "kink:clips:1", "kink:clips:2", "kink:sensory:3"})
DOOR_ASK = ("A quiet one for behind a closed door, if you have the privacy: {task} Skipping costs nothing; once you take it, it counts like any task.")
OPTIONAL_ASK = ("An optional task today, if you want it. Are you alone right now? Alone gets the full version, not alone a discreet one. "
                "Skipping costs nothing; once you take it, it counts like any task.")
PREP_AHEAD = timedelta(minutes=30)      # owner, 2026-11-15: the clean-up heads-up comes this long before an erotic task
# Owner, 2026-11-16 (queue A0): the heads-up goes out only when the task (chosen at the heads-up) goes in your ass; "may" when only one of
# its two versions (alone / not alone) does.
PREP_TEXT = ("Heads-up: your task comes in about 30 minutes, and it {certainty} a plug. Use the toilet now and clean up in the "
             "shower: lukewarm plain water, no soap. Without a douche, a thorough rinse is enough.")
RESTRAINT_SHORT = "Key and shears within reach."   # owner, 2026-11-16: after the stuck cuff, the one line that stays on every restraint task
ASK_KEY = "ask"                          # a planned task not chosen yet: chosen when he answers the alone question
BOTH = frozenset({ALONE, DISCREET})
ALONE_ONLY = frozenset({ALONE})
DISCREET_ONLY = frozenset({DISCREET})

# Owner, 2026-11-15: "build a set of tasks even for a gear I don't have yet and for each do some tag of what gear I need for it, some
# variations if I don't have certain gear and then a list of my gear and it would only use those I have things for." Every gear piece a task
# can need; he keeps the owned list in the DM (`gear`, `gear add blindfold`). DEFAULT_OWNED is his inventory of 2026-11-14 (the blindfold
# broke on 2026-11-15, so it is not owned until he adds it back).
GEAR: dict[str, str] = {
    "bijou_small": "small Crushious Bijou (metal plug, 2.7 cm)",      # owner, 2026-11-25: "I also have this one"
    "deep_diver": "gray Satisfyer Deep Diver (vibrating plug)",
    "bijou_large": "clear Crushious Bijou (metal plug)",
    "gildo_27": "glass Gildo No. 27 plug",
    "plug_joy_medium": "Plug & Joy medium plug",
    "rimfire_s": "Wolf Rimfire S plug",
    "dildo_purple": "purple RealRock dildo",
    "dildo_big": "big Lovetoy dildo",
    "rope_cotton": "red cotton rope",
    "rope_hemp": "natural hemp rope",
    "toy_cuffs": "fluffy cuffs",
    "leather_cuffs": "leather cuffs",
    "padlocks": "small padlocks with keys",
    "blindfold": "blindfold",
    "collar": "collar",
    "clamps": "nipple clamps",
    "gag": "Ouch! ball gag",
    "bondage_harness": "Hidden Desire bondage harness (collar, waist strap, velcro cuffs)",
    "airpods": "AirPods with noise cancellation",          # owner, 2026-11-15 (B5): sensory deprivation
    "leash": "leash",                                       # B6: waiting at the door (clips to the harness waist ring only)
    # D152 (owner, 2026-12-09): generic pieces other wearers own, for the kink catalogue (kinks/); the owner's own tasks never use them.
    "wand": "wand vibrator",
    "clothespins": "clothespins",
    "straps": "bondage straps",
    "handcuffs": "handcuffs",
    "sleeve": "vibrating sleeve",
    "pup_hood": "pup hood",
    "butt_plug": "butt plug",
    "dildo": "dildo",
    # D163: what another wearer trains with at home, for exercise tasks (kinks/); never shown to the owner, whose gym has its own plan.
    "treadmill": "treadmill",
    "rower": "rowing machine",
    "weights": "free weights",
    "bands": "exercise bands",
    "exercise_bike": "exercise bike",
}
GYM = frozenset({"treadmill", "rower", "weights", "bands", "exercise_bike"})
DEFAULT_OWNED = frozenset({"airpods", "deep_diver", "bijou_large", "rimfire_s", "dildo_purple", "dildo_big", "rope_cotton", "rope_hemp", "toy_cuffs",
                           "gag"})
ALL_GEAR = frozenset(GEAR)
# Owner's own gear bought after the 2026-11-14 inventory, added in the bot's wiring for his database only (another wearer starts from nothing).
# 2026-11-25: the small Crushious Bijou ("I also have this one"); 2026-11-28: the parcel ("This has arrived ... You add it").
OWNER_ADDED_GEAR = frozenset({"bijou_small", "leather_cuffs", "gildo_27", "plug_joy_medium"})
GEAR_ALIASES = {"gildo": "gildo_27", "plug_joy": "plug_joy_medium", "plug_and_joy": "plug_joy_medium", "rimfire": "rimfire_s",
                "bijou": "bijou_large", "small_bijou": "bijou_small", "bijou_maly": "bijou_small", "diver": "deep_diver", "cuffs": "leather_cuffs", "padlock": "padlocks", "locks": "padlocks",
                "nipple_clamps": "clamps", "clamp": "clamps", "mask": "blindfold", "harness": "bondage_harness",
                "hidden_desire_harness": "bondage_harness", "ball_gag": "gag", "fluffy_cuffs": "toy_cuffs"}
# Leak audit (owner, 2026-11-16): the catalogue names are the owner's own items. An additional wearer sees each piece by its ROLE and may
# give it their own name (`gear add vibrating plug as black silicone plug`); task texts then use their name (NAME_VARIANTS, longest first).
# Only toys are renamed: restraints, the harness and the collar keep their names, because the safety notes are read from those words.
ROLE: dict[str, str] = {
    "deep_diver": "vibrating plug", "bijou_small": "small metal plug", "bijou_large": "large metal plug", "gildo_27": "glass plug", "plug_joy_medium": "medium plug",
    "rimfire_s": "small plug", "dildo_purple": "suction-cup dildo", "dildo_big": "big dildo", "rope_cotton": "soft rope",
    "rope_hemp": "hemp rope", "toy_cuffs": "fluffy cuffs", "leather_cuffs": "leather cuffs", "padlocks": "small padlocks",
    "blindfold": "blindfold", "collar": "collar", "clamps": "nipple clamps", "gag": "ball gag",
    "bondage_harness": "bondage harness (collar, waist strap, velcro cuffs)", "airpods": "noise-cancelling earphones", "leash": "leash",
    "wand": "wand vibrator", "clothespins": "clothespins", "straps": "bondage straps", "handcuffs": "handcuffs", "sleeve": "vibrating sleeve",
    "pup_hood": "pup hood", "butt_plug": "butt plug", "dildo": "dildo",
    "treadmill": "treadmill", "rower": "rowing machine", "weights": "free weights", "bands": "exercise bands", "exercise_bike": "exercise bike",
}
NAME_VARIANTS: dict[str, tuple[str, ...]] = {
    "deep_diver": ("gray Satisfyer Deep Diver (vibrating plug)", "gray Satisfyer Deep Diver", "gray Deep Diver", "Satisfyer Deep Diver", "Deep Diver"),
    "bijou_small": ("small Crushious Bijou (metal plug, 2.7 cm)", "small Crushious Bijou", "small Bijou"),
    "bijou_large": ("clear Crushious Bijou (metal plug)", "clear Crushious Bijou", "Crushious Bijou", "clear Bijou", "Bijou"),
    "gildo_27": ("glass Gildo No. 27 plug", "glass Gildo No. 27", "Gildo No. 27", "Gildo"),
    "plug_joy_medium": ("Plug & Joy medium plug", "Plug & Joy medium", "Plug & Joy"),
    "rimfire_s": ("Wolf Rimfire S plug", "Wolf Rimfire S", "Rimfire"),
    "dildo_purple": ("purple RealRock dildo", "RealRock dildo"),
    "dildo_big": ("big Lovetoy dildo", "Lovetoy dildo"),
    "airpods": ("AirPods with noise cancellation", "AirPods"),
}
GEAR_ALIASES.update({role.replace(" ", "_"): key for key, role in ROLE.items() if "(" not in role})
GEAR_ALIASES.update({"bondage_harness": "bondage_harness", "earphones": "airpods", "vibrator_plug": "deep_diver", "vibrating_butt_plug": "deep_diver"})
GEAR_ALIASES.update({"magic_wand": "wand", "wand_vibrator": "wand", "clothes_pins": "clothespins", "pegs": "clothespins", "strap": "straps",
                     "short_straps": "straps", "handcuff": "handcuffs", "metal_handcuffs": "handcuffs", "sleeve_vibrator": "sleeve",
                     "hood": "pup_hood", "buttplug": "butt_plug", "plug": "butt_plug", "lovense": "deep_diver", "anal_vibrator": "deep_diver",
                     "dumbbells": "weights", "dumbbell": "weights", "kettlebell": "weights", "kettlebells": "weights", "free_weight": "weights",
                     "resistance_bands": "bands", "elastic_bands": "bands", "band": "bands", "stationary_bike": "exercise_bike", "spin_bike": "exercise_bike",
                     "vibrating_plug": "deep_diver"})      # D152: the generic words another wearer uses

IMPLIED = {"bondage_harness": frozenset({"collar"})}          # the harness has a collar: collar tasks work with it


def effective(owned) -> frozenset:
    """What tasks may use: his gear plus what a piece implies (the harness's collar)."""
    out = set(owned)
    for piece, more in IMPLIED.items():
        if piece in owned:
            out |= more
    return frozenset(out)


@dataclass(frozen=True)
class Task:
    key: str
    text: str                           # the Chaster task: what to do and exactly what the photo shows (plain, like "Show your lockbox")
    kind: str                           # erotic | workout
    needs: frozenset = frozenset()      # gear (GEAR keys) the task needs; given only when he owns all of it
    modes: frozenset = BOTH             # alone | discreet: which answers to "Are you alone right now?" it suits
    uses: frozenset = frozenset()       # main gear for "never two days in a row" (empty: the key's first word)
    dm_note: str = ""                   # said only in the DM, never in Chaster (owner, 2026-11-15: the gag)
    after: tuple = ()                   # (key prefix, n): given only after n verified tasks whose key starts with the prefix


PHOTO_BEHIND = "Photo from behind, waist down only."
# Owner, 2026-11-16 23:35 ("how am I supposed to take a picture with hands behind my head?"): said in the DM only, never in Chaster.
PHOTO_HOW = "For the photo, prop your phone up and use the self-timer; if you can't, one hand on the phone for the shot is fine."

# Owner, 2026-11-14: "make the tasks so that it's not repetitive". Most erotic days are COMPOSED from a pose and one or two add-ons, so there
# are dozens of combinations; a combination used in the last REPEAT_DAYS days is not used again, and the main gear never repeats two days in
# a row. The photo is always from behind, waist down: never his face.
# Alone (owner, 2026-11-15): up to 30 minutes, two add-ons, louder. Discreet: one add-on, at most 15 minutes, quiet.
POSES: tuple[tuple[str, str, int], ...] = (                # (key, words, max minutes alone)
    ("kneel", "kneeling upright, hands on thighs", 30),
    ("fours", "on all fours", 20),
    ("forehead", "kneeling, forehead to the floor", 20),
    ("wall", "facing a wall, hands behind your head", 20),
    ("corner", "kneeling in a corner, hands behind your back", 25),
    ("facedown", "lying face down, legs apart", 30),
)
# D163: a wearer's task ends while they are still alone, with time to dress and put everything away before anyone is home.
CLEAR_UP = timedelta(minutes=10)
LEAST_ROOM = 25                          # minutes: with less time alone than this, no task starts any more
ASK_AGAIN = timedelta(minutes=90)        # "not alone" now: asked again this much later at the earliest, the same day, while the hours last
DISCREET_MINUTES = 15
DEAF_MINUTES = 15                      # B5: sensory deprivation 15 minutes at most
CLAMP_MINUTES = 10
# Each add-on: variations in order of preference, (gear needed, words, modes). The first one he has gear for and that suits the mode is used;
# with none, the add-on is left out. A variation with no gear ("eyes closed") keeps a task alive while a piece is missing.
ADDONS: dict[str, tuple[tuple[frozenset, str, frozenset], ...]] = {
    "vibe": ((frozenset({"deep_diver"}), "Deep Diver in and vibrating", ALONE_ONLY),
             (frozenset({"deep_diver"}), "Deep Diver in, vibrating on its lowest setting", DISCREET_ONLY)),
    "blind": ((frozenset({"blindfold"}), "blindfolded", BOTH),
              (frozenset(), "eyes closed the whole time", BOTH)),
    "cuffs": ((frozenset({"leather_cuffs"}), "wrists in the leather cuffs, buckled together in front", BOTH),
              (frozenset({"toy_cuffs"}), "wrists cuffed in front, key within reach", BOTH)),
    # Owner, 2026-11-15: behind the back starts with the fluffy cuffs (the release lever opens them without the key).
    "cuffs_back": ((frozenset({"toy_cuffs"}), "fluffy cuffs behind your back, lever tested first", ALONE_ONLY),),
    # Owner, 2026-11-15: gag tasks, told by the bot only (never in Chaster's text); hands always free with it.
    "gag": ((frozenset({"gag"}), "", ALONE_ONLY),),
    "thighs": ((frozenset({"rope_cotton"}), "thighs tied with the red rope, shears within reach", BOTH),),
    "collar": ((frozenset({"collar"}), "wearing your collar", BOTH),),
    # Owner, 2026-11-15/16 (B5): sensory deprivation, never with cuffs behind the back, 15 minutes at most, hands free.
    "deaf": ((frozenset({"airpods"}), "AirPods in with noise cancellation on", BOTH),),
    "clamps": ((frozenset({"clamps"}), "clamps on your nipples", BOTH),),
}
# Owner, 2026-11-15 (limits talk): blindfolded in cuffs is fine with the cuffs in front (hands can always reach the blindfold) or, after
# BACK_BLIND_AFTER verified behind-back tasks, behind; never rope on the limbs while blindfolded; one restraint at a time; the gag only with
# hands free.
RESTRAINTS = {"cuffs", "cuffs_back", "thighs"}
_ADDON_BAN = {("deaf", "cuffs_back"), ("deaf", "gag"), ("blind", "thighs"), ("cuffs", "thighs"), ("cuffs", "cuffs_back"), ("cuffs_back", "thighs"),
              ("gag", "cuffs"), ("gag", "cuffs_back"), ("gag", "thighs")}
_POSE_BAN = {("cuffs", "wall"), ("cuffs", "corner"), ("thighs", "wall"), ("thighs", "fours"),
             ("cuffs_back", "wall"), ("cuffs_back", "corner"), ("cuffs_back", "fours")}   # hands are behind / legs must move
BACK_BLIND_AFTER = 3
BLIND_RESTRAINED_MINUTES = 20
# Owner, 2026-11-25: "it doesn't make sense to only do it for 10 minutes if it takes so long to tie it up". A rope tie is held 20, 25 or 30
# minutes; a combination that cannot last 20 (discreet, sensory deprivation, clamps) is not given with rope. Every task time is a multiple of 5
# (owner, same day), except one under 5 minutes.
ROPE_MINUTES = 20
STEP_MINUTES = (10, 15, 20, 25, 30)
GAG_MINUTES = 20
GAG_NOTE = "Ball gag in the whole time (only I know). Out at once if you feel sick or can't breathe freely through your nose."
REPEAT_DAYS = 14
# Owner, 2026-11-16 ("learning what you avoid", option 1): a task he avoided comes back more often. Avoided = postponed with "someone's
# around", or failed (missed, late, rejected) in the last AVOID_DAYS; the health-or-safety button, an exemption, no free slot and a vote
# that never ended NEVER count. Its parts (pose, add-ons, plug ladder, extra, workout) weigh AVOID_WEIGHT in the draw (never more: it is a
# cap, not a ratchet), and an avoided task may come back after AVOID_REPEAT_DAYS instead of REPEAT_DAYS.
AVOID_DAYS = 28
AVOID_WEIGHT = 2.0
AVOID_REPEAT_DAYS = 7

_DD, _BJ = frozenset({"deep_diver"}), frozenset({"bijou_large"})
EXTRAS: tuple[Task, ...] = (
    Task("dildo_kneel", "Kneeling with the purple RealRock dildo stuck to the floor in front of you. Photo of the dildo and your knees only.",
         "erotic", frozenset({"dildo_purple"})),
    Task("dildo_ride", "The purple RealRock dildo stuck to the floor and you riding it, with water-based lube. " + PHOTO_BEHIND,
         "erotic", frozenset({"dildo_purple"}), ALONE_ONLY),
    Task("dildo_size", "The big Lovetoy dildo next to your cage, for size. Photo of the two only.", "erotic",
         frozenset({"dildo_big"})),
    Task("rope_harness", "A chest harness in the red rope. Photo from the neck down, no face. Keep it 20 minutes, shears within reach.",
         "erotic", frozenset({"rope_cotton"}), ALONE_ONLY),
    Task("rope_ankles", "Your ankles tied with the hemp rope. Photo of your ankles only. Keep it 20 minutes, shears within reach.",
         "erotic", frozenset({"rope_hemp"})),
    Task("selfbond_cuffs", "Kneeling, wrists in the leather cuffs locked together in front, key within reach on the floor. " + PHOTO_BEHIND + " 20 minutes.",
         "erotic", frozenset({"leather_cuffs", "padlocks"}), ALONE_ONLY, frozenset({"cuffs"})),
    Task("selfbond_ankles", "Ankles buckled together in the leather cuffs, lying face down, key within reach. " + PHOTO_BEHIND + " 25 minutes.",
         "erotic", frozenset({"leather_cuffs"}), ALONE_ONLY, frozenset({"cuffs"})),
    Task("collar_kneel", "Kneeling in your collar, hands behind your back. Photo from the collar down, chin out of frame, no face. 15 minutes.",
         "erotic", frozenset({"collar"})),
    Task("collar_plug", "Your collar on and the clear Bijou in, on all fours. " + PHOTO_BEHIND + " Collar visible only from behind. 20 minutes.",
         "erotic", frozenset({"collar", "bijou_large"}), ALONE_ONLY, frozenset({"collar", "plug"})),
    Task("clamps_chest", "Clamps on your nipples, kneeling upright. Photo of your chest only, no face. 10 minutes, then off slowly.",
         "erotic", frozenset({"clamps"})),
    Task("clamps_vibe", "Clamps on your nipples, the Deep Diver vibrating in you, on all fours. Photo from the side, neck down only. 10 minutes.",
         "erotic", frozenset({"clamps", "deep_diver"}), ALONE_ONLY, frozenset({"clamps", "vibe"})),
    Task("blind_plug", "Blindfolded, kneeling, the clear Bijou in. " + PHOTO_BEHIND + " 20 minutes.", "erotic",
         frozenset({"blindfold", "bijou_large"}), ALONE_ONLY, frozenset({"blind", "plug"})),
    # Owner, 2026-11-15: the three together (cuffs in front so the blindfold can always come off, quick release in reach).
    Task("blind_cuffs_vibe", "Blindfolded, fluffy cuffs in front, the Deep Diver vibrating in you, kneeling. " + PHOTO_BEHIND + " 20 minutes.",
         "erotic", frozenset({"blindfold", "toy_cuffs", "deep_diver"}), ALONE_ONLY, frozenset({"blind", "cuffs", "vibe"})),
    Task("rope_harness_blind", "A chest harness in the red rope, blindfolded, kneeling. Photo from the neck down, no face. 20 minutes, shears within reach.",
         "erotic", frozenset({"rope_cotton", "blindfold"}), ALONE_ONLY, frozenset({"rope", "blind"})),
    Task("gag_kneel", "Kneeling upright, hands on your thighs, the Bijou in. " + PHOTO_BEHIND + " 20 minutes.", "erotic",
         frozenset({"gag", "bijou_large"}), ALONE_ONLY, frozenset({"gag", "plug"}), GAG_NOTE),
    # Owner, 2026-11-15: longer sessions, especially while doing something else (no restraints; restraint time stays 30 minutes at most).
    Task("wear_diver_long", "The Deep Diver in. Photo of the plug base only. Then keep it in 90 minutes while you do something else.",
         "erotic", _DD, BOTH, frozenset({"vibe"})),
    Task("wear_bijou_long", "The clear Bijou in. Photo of the plug base only. Then keep it in 60 minutes while you do something else.",
         "erotic", _BJ, ALONE_ONLY, frozenset({"plug"})),
    Task("wear_collar_long", "Your collar on. Photo from the collar down, chin out of frame, no face. Keep it on 2 hours.",
         "erotic", frozenset({"collar"}), ALONE_ONLY),
    Task("wear_rope_long", "A chest harness in the red rope under your shirt. Photo from the neck down, no face. Keep it on 60 minutes, shears within reach.",
         "erotic", frozenset({"rope_cotton"}), ALONE_ONLY, frozenset({"rope"})),
    # Owner, 2026-11-15: the Hidden Desire bondage harness. Cuffs clip only to the waist rings (a pull goes to the waist belt, not the neck);
    # the velcro rips open any time. Blindfolded in it only after HD_BLIND_AFTER verified harness tasks.
    Task("hd_front", "In the bondage harness, wrists in its cuffs clipped to the waist rings in front, kneeling. " + PHOTO_BEHIND + " 30 minutes.",
         "erotic", frozenset({"bondage_harness"}), ALONE_ONLY, frozenset({"harness"})),
    Task("hd_back", "In the bondage harness, wrists clipped to the waist rings behind you, kneeling. " + PHOTO_BEHIND + " 30 minutes.",
         "erotic", frozenset({"bondage_harness"}), ALONE_ONLY, frozenset({"harness"})),
    Task("hd_back_vibe", "In the bondage harness, wrists clipped behind you, the Deep Diver vibrating in you. " + PHOTO_BEHIND + " 20 minutes.",
         "erotic", frozenset({"bondage_harness", "deep_diver"}), ALONE_ONLY, frozenset({"harness", "vibe"})),
    Task("hd_blind", "In the bondage harness, blindfolded, wrists clipped to the waist rings in front, kneeling. " + PHOTO_BEHIND + " 20 minutes.",
         "erotic", frozenset({"bondage_harness", "blindfold"}), ALONE_ONLY, frozenset({"harness", "blind"}), after=("hd_", 3)),
    Task("hd_quiet", "The bondage harness on, cuffs open, kneeling quietly. Photo from the collar down, chin out of frame, no face. 15 minutes.",
         "erotic", frozenset({"bondage_harness"}), DISCREET_ONLY, frozenset({"harness"})),
    Task("plug_quiet", "The clear Bijou in, lying on your bed. Photo of the plug base only. Then keep it in 30 minutes at your desk.",
         "erotic", _BJ, DISCREET_ONLY, frozenset({"plug"})),
    # Owner, 2026-11-15/16 (B4, P7): prostate training, alone only; doing the session counts, an orgasm is not required, and a hands-free one
    # never counts as a release or touches tokens. At most once in REPEAT_DAYS like every fixed task.
    Task("prostate_training", "Prostate training: the Deep Diver in, lying down, hands off the cage. Photo of the plug base only. "
         "25 minutes, vibration your choice.", "erotic", frozenset({"deep_diver"}), ALONE_ONLY, frozenset({"plug"}),
         dm_note="Doing the session is what counts. A hands-free orgasm is allowed and is never counted as a release."),
    # B5: sensory deprivation, hands always free.
    Task("sensory_kneel", "Kneeling, blindfolded, AirPods in with noise cancellation on, hands on your thighs. " + PHOTO_BEHIND + " 15 minutes.",
         "erotic", frozenset({"blindfold", "airpods"}), BOTH, frozenset({"blind", "deaf"})),
    Task("sensory_kneel_eyes", "Kneeling, eyes closed the whole time, AirPods in with noise cancellation on, hands on your thighs. " + PHOTO_BEHIND
         + " 15 minutes.", "erotic", frozenset({"airpods"}), BOTH, frozenset({"blind", "deaf"})),
    # B6: waiting at the door on a leash: the harness waist ring to the door handle, never the collar.
    Task("door_wait", "Kneeling at the door, the leash from your harness waist ring to the door handle. Photo of the leash on the handle only. "
         "10 minutes.", "erotic", frozenset({"bondage_harness", "leash"}), ALONE_ONLY, frozenset({"harness", "leash"})),
)
WORKOUTS: tuple[Task, ...] = (
    Task("workout_squats", "The bar in your rack after 5 sets of squats. Photo of the bar and your legs only.", "workout"),
    Task("workout_pullups", "5 sets of pull-ups done, the last one with your vest. Photo of the bar and your hands only.", "workout"),
    Task("workout_pushups", "50 push-ups on your handles with the gray Deep Diver in. Photo from the side, neck down only.", "workout", _DD,
         uses=frozenset({"workout", "vibe"})),
    Task("workout_plank", "A 3-minute plank, cage visible. Photo from the side, neck down only.", "workout"),
    Task("workout_bike", "10 rounds of 20 s hard / 40 s easy on the air bike. Photo of the bike's display only.", "workout"),
    Task("workout_incline", "20 minutes of incline walking on the treadmill. Photo of the treadmill display only.", "workout"),
    Task("workout_calves", "4 sets of calf raises with the bar. Photo of the bar and your calves only.", "workout"),
    Task("workout_cable", "4 sets of cable rows on the Laubr. Photo of the stack and the handle only.", "workout"),
    Task("workout_log", "Workout done. Photo of the gym only.", "workout"),
)
# Owner, 2026-11-17: another wearer with no approved task that fits today gets only what their spot checks (which they agreed to) already
# ask: nothing they did not approve.
NO_PHOTO_FALLBACK = "Kneel for 5 minutes, hands on your thighs, and think about who holds your key."      # D162: nothing to show, so something to do
CUSTOM_FALLBACK = Task("custom:fallback", "Show your locked cage. Photo of the cage only.", "erotic")
# D228 (owner, 2026-12-17: "give him a non-erotic task when not alone"): a wearer whose erotic tasks come only while alone gets one of these
# instead when they answer that somebody is around. Body weight only, quiet, nothing to show but the floor; done on their word when they
# have photos off. Never erotic, so it may run whoever is home.
NOT_ALONE_TASKS: tuple[Task, ...] = (
    Task("plain:squats", "3 rounds of 20 squats and a 45-second wall sit, 1 minute rest between rounds. Photo of the floor only.", "workout"),
    Task("plain:core", "3 rounds of a 40-second plank and 15 glute bridges. Photo of the floor only.", "workout"),
    Task("plain:lunges", "3 rounds of 10 lunges per leg and 20 calf raises. Photo of the floor only.", "workout"),
    Task("plain:circuit", "4 rounds of 15 squats, 20 jumping jacks and a 30-second plank. Photo of the floor only.", "workout"),
    Task("plain:stairs", "10 minutes of brisk stair climbs or step-ups at home, no stopping. Photo of the stairs only.", "workout"),
)
CATALOG: tuple[Task, ...] = EXTRAS + WORKOUTS                # the fixed tasks (composed and ladder tasks are built when picked)
_BY_KEY = {t.key: t for t in CATALOG}


def suits(task: Task, owned: frozenset | set, mode: str) -> bool:
    """He owns everything the task needs and it suits his answer to "Are you alone right now?"."""
    return task.needs <= owned and mode in task.modes


def _variation(addon: str, owned, mode: str) -> str | None:
    for needs, words, modes in ADDONS[addon]:
        if needs <= owned and mode in modes:
            return words
    return None


def task_parts(key: str) -> set[str]:
    """The parts of a task that avoidance is remembered by: a composed task's pose and add-ons, the plug ladder, a workout, or the key itself."""
    if key.startswith("pose:"):
        pose, _, addons = key[len("pose:"):].partition("+")
        return {f"pose:{pose}", *(f"addon:{a}" for a in addons.split("+") if a)}
    if key.startswith("plug:"):
        return {"plug"}
    if key.startswith(("workout_", "training:")):
        return {"workout"}
    return {key}


def compose(rng, banned: set[str], yesterday_gear: set[str], owned=ALL_GEAR, mode: str = ALONE, *, back_blind_ok: bool = False,
            avoided: frozenset = frozenset()) -> Task | None:
    """A pose plus add-ons (two at most when alone, one when not), never a combination in `banned`, never yesterday's main gear, and only
    variations he has the gear for. None when nothing new is left."""
    combos = []
    names = [a for a in ADDONS if _variation(a, owned, mode) is not None]
    options = [(a,) for a in names] + ([(a, b) for i, a in enumerate(names) for b in names[i + 1:]] if mode == ALONE else [])
    for pose, words, minutes in POSES:
        for addons in options:
            if any((a, b) in _ADDON_BAN or (b, a) in _ADDON_BAN for a in addons for b in addons if a != b):
                continue
            if {"blind", "cuffs_back"} <= set(addons) and not back_blind_ok:
                continue
            if any((a, pose) in _POSE_BAN for a in addons) or set(addons) & yesterday_gear:
                continue
            key = "pose:" + pose + "+" + "+".join(addons)
            if key not in banned and _cap(minutes, addons, mode) >= _floor(addons):
                combos.append((key, words, minutes, addons))
    if not combos:
        return None
    weights = [AVOID_WEIGHT if task_parts(c[0]) & avoided else 1.0 for c in combos]
    key, words, minutes, addons = rng.choices(combos, weights=weights)[0] if avoided else rng.choice(combos)
    cap, floor = _cap(minutes, addons, mode), _floor(addons)
    minutes = rng.choice([m for m in STEP_MINUTES if floor <= m <= cap])
    parts = ", ".join(w for w in (_variation(a, owned, mode) for a in addons) if w)
    needs = frozenset().union(*(next(n for n, w, _m in ADDONS[a] if w == _variation(a, owned, mode)) for a in addons))
    shown = f"{words[:1].upper()}{words[1:]}, {parts}." if parts else f"{words[:1].upper()}{words[1:]}."
    return Task(key, f"{shown} {PHOTO_BEHIND} {minutes} minutes.", "erotic", needs, frozenset({mode}),
                dm_note=GAG_NOTE if "gag" in addons else "")


def _cap(minutes: int, addons, mode: str) -> int:
    """The longest a composed task may last: the pose's own maximum, cut by the mode and each add-on's limit."""
    cap = min(minutes, DISCREET_MINUTES) if mode == DISCREET else minutes
    if "clamps" in addons:
        cap = min(cap, CLAMP_MINUTES)
    if "gag" in addons:
        cap = min(cap, GAG_MINUTES)
    if "deaf" in addons:
        cap = min(cap, DEAF_MINUTES)
    if "blind" in addons and set(addons) & RESTRAINTS:
        cap = min(cap, BLIND_RESTRAINED_MINUTES)
    return cap


def _floor(addons) -> int:
    """The shortest a composed task may last: a rope tie is worth holding (owner, 2026-11-25)."""
    return ROPE_MINUTES if "thighs" in addons else min(STEP_MINUTES)


# Bug fix 2026-11-17 (owner: "never two anal sessions in two days ... yesterday and the day before?"): the plug ladder was remembered as "plug"
# and the Deep Diver add-on as "vibe", so a ladder day was followed by a vibe day. Anything in him is one gear for the two-day rule.
ANAL = frozenset({"plug", "vibe"})


def gear_of(key: str) -> set[str]:
    """The main gear a task used (for "never two days in a row"); a plug of any kind counts as all of ANAL."""
    if key.startswith("track:"):                  # owner, 2026-11-28: training tracks (obedience/tracks.py)
        from obedience.tracks import track_uses
        gear = set(track_uses(key)) or {key}
    elif key.startswith("pose:"):
        gear = set(key.split("+")[1:])
    elif key.startswith("plug:"):
        gear = {"plug"}
    elif (task := _BY_KEY.get(key)) is not None and task.uses:
        gear = set(task.uses)
    else:
        gear = {key.split("_")[0]}
    return gear | ANAL if gear & ANAL else gear


# Owner, 2026-11-16 23:35: the voters in Chaster don't know his toys by name, so they see what each one is; whether it vibrates is not shown
# (a photo cannot show it; the DM keeps it).
_SHORT_NAMES = {"small Crushious Bijou": "small metal plug", "gray Satisfyer Deep Diver": "vibrating plug", "clear Crushious Bijou": "clear plug", "glass Gildo No. 27": "glass plug",
                "Plug & Joy medium": "plug", "Wolf Rimfire S": "large plug",
                "Deep Diver": "vibrating plug", "Bijou": "clear plug", "Gildo": "glass plug", "Plug & Joy": "plug", "Rimfire": "large plug"}
_VIBRATING = ("in and vibrating", " in, vibrating on its lowest setting")


def chaster_brief(text: str) -> str:
    """Owner, 2026-11-15 ("who doesn't use lube?"): what the voters in Chaster see is only what he does and what the photo shows. The DM keeps
    the full task (lube, warm-up, how long); Chaster drops those sentences and uses the plugs' short names."""
    import re
    for words in _VIBRATING:
        text = text.replace(words, " in" if words.startswith(" ") else "in")
    for long, short in _SHORT_NAMES.items():
        text = text.replace(long, short)
    text = text.replace("vibrating plug plug", "vibrating plug").replace("plug (vibrating plug)", "plug")
    text = re.sub(r",? with [^.]*lube", "", text)
    kept = []
    for s in re.split(r"(?<=\.)\s+", text.strip()):
        if not s or re.match(r"(then )?(keep it|warm up)", s, re.I):
            continue
        timed = re.match(r"(\d+)\s*(minutes?|hours?)\b(.*)", s, re.I)
        if timed:
            rest = timed.group(3).strip()
            if not rest or rest[0] in ",." or rest.lower().startswith(("then", "at most")):
                continue                                    # "10 minutes, then off slowly.": a duration only
            s = rest[0].upper() + rest[1:]                  # "20 minutes kneeling, ..." -> "Kneeling, ..."
        kept.append(s)
    return " ".join(kept) or text


_ANAL = ("plug", "deep diver", "bijou", "gildo", "rimfire", "riding")


def uses_anal(text: str) -> bool:
    """Owner, 2026-11-16 (A0): the task puts something in his ass (a plug or the Deep Diver, or riding a dildo)."""
    t = text.lower()
    return any(w in t for w in _ANAL)


TOY_OFFER = "Press \"It's in: run it\" once it's in and I'll control it myself; if I can't reach it, run it yourself as written."
TOY_STOPPED = "Stopped."
# Owner, 2026-11-23: a confirmation at the start of each session (with the check buzz).
TOY_STARTED = ("Connected to your Deep Diver: you should have felt a short buzz. If you didn't, press Stop and check the toy and Intiface. "
               "It starts slow and builds.")     # owner, 2026-11-25: the slow warm-up felt like it wasn't working
# Live, 2026-11-25: Intiface was running but the toy wasn't advertising (it had to be forgotten and paired again in Windows).
TOY_NOT_FOUND = ("Intiface is running, but I couldn't find your Deep Diver. Is it switched on (light blinking) and not connected to the "
                 "Satisfyer app on your phone? If it still isn't found, remove it in Windows Bluetooth settings and pair it again. Then press "
                 "Try again.")
# Owner, 2026-11-23: "Pause" / "Continue" on a session the bot runs. The session's time waits, and the photo deadline moves by the time paused,
# never past midnight of the task's day. Pauses are not limited (the time left still has to be done).
TOY_PAUSED = ("Paused: the toy is off and its time waits for you. Your photo deadline moves by however long you pause, midnight at the "
              "latest.")
TOY_PROBLEM = ("I couldn't reach your Deep Diver (Intiface open on the PC, toy on and near it?). Fix that and press Try again (or send "
               "\"run toy\", or \"run toy 45\" for the minutes left), or run it yourself as the task says.")   # live, 2026-11-23: the Try again button (the first button was gone after one press)
TOY_DEFAULT_MINUTES = 20
# Tasks with no time of their own (decided by Claude, 2026-11-28, owner may change): 50 push-ups take a few minutes, not 20.
TOY_TASK_MINUTES = {"board:pushups_diver": 10}
TOY_ASK = "How was that?"
TOY_ANSWERS = (("toyweak", "Too weak"), ("toyright", "Right"), ("toymuch", "Too much"))


def uses_toy(text: str) -> bool:
    """Owner, 2026-11-17: the tasks the bot can run the vibration for: the ones with his Deep Diver in."""
    return "Deep Diver" in text


def task_minutes(text: str) -> int:
    """Owner, 2026-11-16 (A0): the task's own time (warm-up, holding and wearing times added up), for the photo deadline."""
    import re
    total = 0
    for n, unit in re.findall(r"(\d+)\s*(minutes?|hours?)", text):
        total += int(n) * (60 if unit.startswith("hour") else 1)
    return total


def is_restraint(text: str) -> bool:
    t = text.lower()
    return any(w in t for w in ("rope", "cuff", "tied", "clipped"))


def safety_notes(text: str) -> str:
    """Safety lines for the DM, from what the task names (owner, 2026-11-15: in both modes)."""
    t = text.lower()
    notes = []
    if any(w in t for w in ("rope", "cuff", "tied", "clipped")):
        notes.append("Key or quick release and shears (or scissors) within reach the whole time; never rope on your limbs while blindfolded; "
                     "free yourself at once if anything tingles, goes numb or cold.")
    if "behind your back" in t and "fluffy" in t:
        notes.append("Test the fluffy cuffs' release lever before you put them on behind your back.")
    if "bondage harness" in t:
        notes.append("Clip the cuffs only to the waist rings, never to the collar ring; the velcro rips open any time.")
    if "collar" in t and "bondage harness" not in t:
        notes.append("The collar stays loose enough for two fingers and is never tied, clipped or locked to anything.")
    if "clamp" in t:
        notes.append("Clamps come off after 10 minutes at most, slowly, one at a time.")
    if "leash" in t:
        notes.append("The leash clips only to the harness waist ring, never the collar; the clip opens with one hand and shears are within reach.")
    return " ".join(notes)


@dataclass(frozen=True)
class Plug:
    key: str                                 # also its GEAR key: on the ladder only when he owns it
    name: str
    diameter_cm: float
    lube: str                                # what the plug's material takes
    warm_up: str | None = None               # owner, 2026-11-25: its own warm-up plug (a GEAR key) instead of the rung below


# Sizes from sexshop51.cz product pages and retailer specs (2026-11-14). A rung counts only when its plug is in his gear list.
# Research (2026-11-14): warm up on the size below, short sessions growing slowly, rest days between sessions, water-based lube on silicone
# and PVC, never numbing lube, never overnight, stop at pain or bleeding.
PLUG_LADDER: tuple[Plug, ...] = (
    Plug("deep_diver", "gray Satisfyer Deep Diver", 3.3, "water-based lube"),
    Plug("bijou_large", "clear Crushious Bijou", 4.1, "plenty of lube", warm_up="bijou_small"),   # owner, 2026-11-25: "warm up with it for the larger bijou"
    Plug("gildo_27", "glass Gildo No. 27", 4.5, "plenty of lube"),
    Plug("plug_joy_medium", "Plug & Joy medium", 5.5, "water-based lube"),
    Plug("rimfire_s", "Wolf Rimfire S", 6.0, "water-based lube"),
)
# Warm-up plugs that are not rungs of their own (owner, 2026-11-25: the small Bijou, 2.7 cm, only warms up for the large Bijou).
GEAR_WARM_UP_NAMES = {"bijou_small": "small Crushious Bijou"}
LADDER_STEP = 3                          # verified wears on a rung before the next one
LADDER_SHARE = 1 / 3                     # of erotic days
LADDER_MINUTES = (20, 30, 45, 60)        # wearing time by verified wears at the current rung


@dataclass(frozen=True, kw_only=True)
class Ports:
    lock_id: Callable[[datetime], str | None]
    halted: Callable[[], bool]
    paused: Callable[[datetime], bool]
    free_time: Callable[[datetime], bool]                  # the moment is in free time (not quiet, not work hours)
    today: Callable[[datetime], date]                      # the wearer's local date
    local_clock: Callable[[datetime], str]
    slot_taken: Callable[[], bool]                         # an open spot check holds Chaster's one task slot
    raise_failure: Callable[[dict, str, datetime], None]   # (row, reason, now): the infractions path
    in_exemption: Callable[[], bool] = lambda: False       # a wear exemption is in force: no tasks (owner, 2026-11-14)
    training: Callable[[date], object] | None = None       # Q4c: training.service.TrainingPlan.day_task (the plan's session, or None)
    training_tick: Callable[[datetime], None] | None = None  # Q4c: the Monday question about the short session
    feature_on: Callable[[str], bool] = lambda feature: True   # owner, 2026-11-16 (features/): "workouts", "erotic_tasks"
    midnight: Callable[[date], datetime] | None = None     # the end of a local day (owner, 2026-11-23: a toy pause moves a deadline up to it)
    # D172: when another wearer's training session may be given: any time outside quiet hours, so it comes in the morning and the day is theirs to
    # place it; None (the owner): free_time.
    workout_time: Callable[[datetime], bool] | None = None
    task_time: Callable[[datetime], bool] | None = None    # D161: when the daily task may come (the hours a wearer is alone); None: free_time
    # D271: None, or a reader of the hours a closed-door task may be offered in (read once per use): their own check-in hours, else free time
    door_time: Callable[[], Callable[[datetime], bool]] | None = None
    alone_until: Callable[[datetime], datetime | None] = lambda at: None   # D163: the end of the hours they are alone, while they are; else None
    only_alone: Callable[[datetime], bool] = lambda at: False     # D163: tasks only while alone, so "not alone" means no task instead of a discreet one
    window_started: Callable[[], datetime | None] = lambda: None   # the running Penalty Window's start (owner, 2026-12-02: no extra task in its first day)


def get_verified_training(core: CoreDatabase, user_id: str, local_date: str) -> list[str]:
    """Read-only (owner, 2026-11-15: a training session verified in Chaster earns token progress): the catalog keys of that local day's
    training sessions the community verified ("training:upper", "training:short:upper_short", ...)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND status = 'passed' "
                            "AND outcome = 'verified' AND catalog_key LIKE 'training:%'", (user_id, local_date))
    return [r["catalog_key"] for r in rows]


def get_training_verified_since(core: CoreDatabase, user_id: str, since: str) -> bool:
    """Read-only (earn the release, owner 2026-11-15): a training session verified (or credited) at or after `since`."""
    with core.transaction() as tx:
        return tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND status = 'passed' AND outcome = 'verified' "
                            "AND catalog_key LIKE 'training:%' AND decided_at >= ?", (user_id, since)) is not None


HIS_WORD = "his_word"                  # D162: review_status of a task he marked as done himself, with no photo and no vote
SCREENSHOT = "app_screenshot"          # D199: review_status of a training session shown done by a screenshot of his workout app
SCREENSHOT_LINE = "No photo? A screenshot of the finished workout in your app, sent here before the deadline, counts too."
IN_CHASTER = "in Chaster, "            # how the state of a task that is out begins, with or without a photo


def task_photos_on(core: CoreDatabase, user_id: str) -> bool:
    """Read-only (D162): whether this wearer's tasks end with a photo. They do unless the owner switched it off."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT is_on FROM task_photos WHERE user_id = ?", (user_id,))
    return row is None or bool(row["is_on"])


def set_task_photos(core: CoreDatabase, user_id: str, on: bool, now: datetime) -> None:
    """The owner's switch for another wearer (CLI `tenants task-photos`); the only writer of task_photos."""
    def write(tx: Transaction, _s: object) -> None:
        tx.execute("INSERT INTO task_photos (user_id, is_on, changed_at) VALUES (?, ?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET is_on = excluded.is_on, changed_at = excluded.changed_at", (user_id, int(on), _iso(now)))
        write_event(tx, DomainEvent(event_type="obedience.task_photos_changed", source_module="obedience", occurred_at=now,
                                    payload={"user_id": user_id, "is_on": on}))

    apply_transition(core, write=write)
    decision("obedience", f"Photos of tasks turned {'on' if on else 'off'}.", user_id=user_id)


def without_photo(text: str) -> str:
    """D162: the task without its "Photo ..." sentence; everything else stays as written."""
    kept = re.sub(r"(?:^|(?<=[.!?\"'\u201d\u2019)])\s+)Photos?\b[^.]*(?:\.|$)", " ", text)
    return " ".join(kept.split()) or text


_STATE_WORDS = {"planned": "planned for later today",
                # D210 (live, 2026-12-15: with the question open, "anything else you expect of me today?" got "You don't have a task for today")
                "asking": "still open today: \"Are you alone right now?\" is not answered yet; the task is chosen and starts when he says he is alone", "assigned": "in Chaster, photo not sent yet",
                "submitted": "photo sent, the community vote is running", "passed": "verified", "failed": "failed (the deadline passed or the photo was rejected): decided, nothing can be sent for it any more",
                "cancelled": "cancelled, no consequence", "skipped": "skipped, no consequence"}


def get_obedience_today(core: CoreDatabase, user_id: str, local_date: str, clock: Callable[[datetime], str] | None = None) -> list[dict]:
    """Read-only (bug fix 2026-11-15): today's tasks and where each stands, in plain words, for the conversation context. `clock` (a time as the wearer reads it) adds until
    when an open one is due (D183)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT catalog_key, text, status, outcome, slot, review_status, deadline FROM obedience_tasks WHERE user_id = ? AND local_date = ? "
                            "ORDER BY slot", (user_id, local_date))
    photos = task_photos_on(core, user_id)
    out = []
    for r in rows:
        # Bug fix 2026-11-17: "I wanna do a leg day today" got "that's not changing anything, you're going to do it": the short session is
        # optional (Q4c), so the model must know it, and that wanting to do it is not pushback.
        kind = ("optional short training session (his own choice: skipping it costs nothing; wanting to do it deserves encouragement)"
                if r["catalog_key"].startswith("training:short:") else
                "training session" if r["catalog_key"].startswith("training:") else
                "optional obedience task (skipping it when asked costs nothing; once he takes it, it counts)" if r["slot"] in (OPTIONAL_SLOT, *DOOR_SLOTS) else (
            "task of their one-year program (a weekly evening, an inspection, toy care or an exam; not doing it is a missed check-in)" if r["catalog_key"].startswith(PROGRAM) else
            "task-board task" if r["catalog_key"].startswith("board:") else "task set by Claude" if r["catalog_key"] == CLAUDE_KEY else
            "punishment your keyholder chose" if r["catalog_key"].startswith(PUNISH_KEY) else "obedience task"))
        state = _STATE_WORDS.get(r["status"], r["status"])
        if r["status"] == "passed" and r["outcome"] != "verified":
            state = "closed without a verdict, no consequence"
        elif r["slot"] in DOOR_SLOTS and r["status"] == "asking":
            state = "offered for behind a closed door: he may take it or skip it"
        elif r["review_status"] == HIS_WORD:
            state = "done (on his word; no photo was needed)"
        elif not photos and r["status"] == "assigned":
            state = IN_CHASTER + "not done yet. No photo is needed: he marks it as done in Chaster or says here that it's done"
        elif not photos and r["status"] == "failed":
            state = "failed (not done by the deadline): decided"
        due = {"due": clock(_parse_iso(r["deadline"]))} if clock is not None and r["status"] == "assigned" and r["deadline"] else {}
        # D227 (live, 2026-12-17: after "I am not alone" took today's task off, the model said "today's task hasn't been chosen yet"): a task
        # that is closed without ever being chosen is no task at all today, never one still to come.
        unnamed = ("chosen when he says he is alone" if r["status"] == "asking" else
                   "none: it came off before a task was chosen" if r["status"] in ("skipped", "cancelled", "failed") else "not chosen yet")
        # D289: a mandatory task whose question is unanswered has no deadline yet, but counts as missed at midnight.
        asking = {"asking": True} if r["status"] == "asking" and r["slot"] not in (OPTIONAL_SLOT, *DOOR_SLOTS) else {}
        out.append({"kind": kind, "task": chaster_brief(r["text"] or "") or unnamed, "state": state, **due, **asking})
    return out


def get_verified_task_ids_since(core: CoreDatabase, user_id: str, since: str) -> list[str]:
    """Read-only (forms of address): ids of tasks verified since an ISO time."""
    with core.transaction() as tx:
        return [r["id"] for r in tx.fetch_all("SELECT id FROM obedience_tasks WHERE user_id = ? AND status = 'passed' AND outcome = 'verified' "
                                              "AND decided_at >= ? AND catalog_key NOT LIKE 'kneel:%'", (user_id, since))]


def get_surprise_rewards(core: CoreDatabase, user_id: str, lo: str, hi: str):
    """Read-only (research a, owner 2026-11-15): the surprise rewards of tasks verified in [lo, hi), as a Decimal."""
    from decimal import Decimal
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT surprise FROM obedience_tasks WHERE user_id = ? AND surprise IS NOT NULL AND decided_at >= ? AND decided_at < ?",
                            (user_id, lo, hi))
    return sum((Decimal(r["surprise"]) for r in rows), Decimal(0))


def get_training_outcomes(core: CoreDatabase, user_id: str, start: str, end: str) -> dict[str, dict]:
    """Read-only: local date -> {catalog_key, status, outcome} of the training sessions from `start` to `end` (inclusive local dates)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT local_date, catalog_key, status, outcome FROM obedience_tasks WHERE user_id = ? AND local_date BETWEEN ? AND ? "
                            "AND catalog_key LIKE 'training:%'", (user_id, start, end))
    return {r["local_date"]: {"catalog_key": r["catalog_key"], "status": r["status"], "outcome": r["outcome"]} for r in rows}


def get_training_rows(core: CoreDatabase, user_id: str, start: str, end: str) -> list[dict]:
    """Read-only (D273): every training task from `start` to `end` (inclusive local dates), with its id and when it was decided."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT id, local_date, catalog_key, status, outcome, decided_at FROM obedience_tasks WHERE user_id = ? "
                                              "AND local_date BETWEEN ? AND ? AND catalog_key LIKE 'training:%' ORDER BY local_date", (user_id, start, end))]


def get_task_keys(core: CoreDatabase, user_id: str, task_ids: list[str]) -> dict[str, str]:
    """Read-only (owner, 2026-12-06): obedience task id -> its catalogue key, for the given ids."""
    if not task_ids:
        return {}
    marks = ",".join("?" for _ in task_ids)
    with core.transaction() as tx:
        rows = tx.fetch_all(f"SELECT id, catalog_key FROM obedience_tasks WHERE user_id = ? AND id IN ({marks})", (user_id, *task_ids))
    return {r["id"]: r["catalog_key"] or "" for r in rows}


def get_plans_days(core: CoreDatabase, user_id: str, start: str, end: str) -> list[str]:
    """Read-only (owner, 2026-11-29): the local dates from `start` to `end` (inclusive) on which a task came off for "I have plans"."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT DISTINCT local_date FROM obedience_tasks WHERE user_id = ? AND outcome = 'plans' AND catalog_key NOT LIKE 'kneel:%' AND local_date BETWEEN ? AND ? "
                            "ORDER BY local_date", (user_id, start, end))
    return [r["local_date"] for r in rows]


def get_health_cancels(core: CoreDatabase, user_id: str, lo: str, hi: str) -> list[str]:
    """Read-only (G2, owner 2026-11-15): when a task was cancelled with "I can't now (health or safety)", in [lo, hi)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT decided_at FROM obedience_tasks WHERE user_id = ? AND outcome = 'health_or_safety' AND decided_at >= ? AND decided_at < ?",
                            (user_id, lo, hi))
    return [r["decided_at"] for r in rows]


def plan_extra_task(core: CoreDatabase, user_id: str, day: date, planned_at: datetime, now: datetime, *, anytime: bool = False) -> str | None:
    """Owner, 2026-11-15 (migration 077; `python -m cli obedience-extra`): ONE extra erotic task for `day` (slot 1), beside the day's own task.
    It runs like any other: at `planned_at` he is asked "Are you alone right now?", then the task goes to Chaster when its one task slot is free
    (after the day's own task), photo and community review, same consequences. Skipped without consequence if his free time is over first.
    `anytime` (the owner's one-time exception, migration 078): it may start and run outside free time (quiet hours). None when an extra
    task already exists for that day."""
    row_id = str(uuid.uuid4())

    def write(tx: Transaction, _s: object) -> bool:
        done = tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot, "
                          "anytime) VALUES (?, ?, ?, ?, '', ?, 'planned', ?, 1, ?)",
                          (row_id, user_id, day.isoformat(), ASK_KEY, _iso(planned_at), _iso(now), 1 if anytime else 0)).rowcount
        if done:
            write_event(tx, DomainEvent(event_type="obedience.extra_planned", source_module="obedience", occurred_at=now,
                                        payload={"obedience_task_id": row_id}))
        return bool(done)

    if not apply_transition(core, write=write):
        return None
    decision("obedience", "An extra obedience task was filed by the owner.", day=day.isoformat(), planned_at=_iso(planned_at))
    return row_id


def plan_board_task(core: CoreDatabase, user_id: str, day: date, key: str, text: str, now: datetime) -> str | None:
    """The task board (owner, 2026-11-15): a board task he starts now becomes an obedience task (slot 2 of the day; one a day), run the usual
    way: Chaster task, photo, community vote, the usual consequences. None when today's board slot is already used."""
    row_id = str(uuid.uuid4())

    def write(tx: Transaction, _s: object) -> bool:
        return tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) "
                          "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, 2)", (row_id, user_id, day.isoformat(), f"board:{key}", text, _iso(now), _iso(now))).rowcount == 1

    return row_id if apply_transition(core, write=write) else None


PROGRAM = "kneel:"                        # D299: catalog keys of the one-year program's tasks (protocol/program.py): kneel:evening, kneel:exam:1, ...
PROGRAM_NOTE = "It's part of your program: not doing it counts as a missed check-in, nothing more. Stop at once if anything hurts or goes numb."
PROGRAM_START_BY = timedelta(minutes=45)  # not in Chaster by then (the task slot stayed taken): skipped, never missed


def plan_program_task(core: CoreDatabase, user_id: str, day: date, key: str, text: str, planned_at: datetime, now: datetime) -> str | None:
    """D299: an evening, an exam, a Sunday inspection or toy care of the one-year program, in slot 4 (one a day). A miss is a missed check-in
    (protocol/ writes it), never an obedience failure. None when today already has one."""
    assert key.startswith(PROGRAM)
    row_id = str(uuid.uuid4())

    def write(tx: Transaction, _s: object) -> bool:
        return tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) "
                          "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, 4)",
                          (row_id, user_id, day.isoformat(), key, text, _iso(planned_at), _iso(now))).rowcount == 1

    return row_id if apply_transition(core, write=write) else None


def get_program_tasks(core: CoreDatabase, user_id: str, start: date, end: date) -> list[dict]:
    """Read-only (D299): the program's tasks of these local dates (inclusive)."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT id, local_date, catalog_key AS key, status, outcome FROM obedience_tasks WHERE user_id = ? "
                                              "AND catalog_key LIKE 'kneel:%' AND local_date BETWEEN ? AND ? ORDER BY local_date",
                                              (user_id, start.isoformat(), end.isoformat()))]


def set_program_text(core: CoreDatabase, user_id: str, row_id: str, text: str) -> bool:
    """D299: the evening the wearer picked, while it is not out yet."""
    return bool(apply_transition(core, write=lambda tx, _s: tx.execute(
        "UPDATE obedience_tasks SET text = ? WHERE id = ? AND user_id = ? AND status = 'planned' AND catalog_key LIKE 'kneel:%'",
        (text, row_id, user_id)).rowcount == 1))


def program_reward(key: str) -> str | None:
    """D299: what a passed exam pays toward a token; None for everything else."""
    from protocol.program import EXAM_REWARD
    return EXAM_REWARD.get(int(key.rsplit(":", 1)[1])) if key.startswith("kneel:exam:") else None


def get_obedience_state(core: CoreDatabase, row_id: str) -> tuple[str, str | None] | None:
    """Read-only: (status, outcome) of one obedience task."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT status, outcome FROM obedience_tasks WHERE id = ?", (row_id,))
    return None if row is None else (row["status"], row["outcome"])


# Owner, 2026-12-06 ("Make the system know about this workout"): Claude may also count a session the bot never saw done (the PC slept
# through 22 Nov's upper day, so it was skipped for no free time; his workout app shows it). Never a missed or health-cancelled one.
CLAUDE_CREDITABLE = (("cancelled", "exemption"), ("skipped", "no_free_slot"), ("cancelled", "plans"))


def credit_training(core: CoreDatabase, user_id: str, local_date: str, now: datetime, *,
                    creditable: tuple[tuple[str, str], ...] = (("cancelled", "exemption"),), by: str = "owner_credit",
                    reason: str | None = None) -> bool:
    """Owner, 2026-11-15 (`python -m cli obedience-credit-training`): a training session a wear exemption cancelled before its photo (the bug
    fixed the same day) counts as verified on the owner's word. Only such a row; True when one was credited. Claude's `training-credit`
    (2026-12-06) passes CLAUDE_CREDITABLE and by="claude_credit". The day's evaluation has already run, so a credit earns nothing."""
    pairs = " OR ".join("(status = ? AND outcome = ?)" for _ in creditable)

    def write(tx: Transaction, _s: object) -> str | None:
        row = tx.fetch_one("SELECT id FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND catalog_key LIKE 'training:%' "
                           f"AND ({pairs})", (user_id, local_date, *(v for p in creditable for v in p)))
        if row is None:
            return None
        tx.execute("UPDATE obedience_tasks SET status = 'passed', outcome = 'verified', review_status = ?, decided_at = ? WHERE id = ?",
                   (by, _iso(now), row["id"]))
        payload = {"obedience_task_id": row["id"]} | ({"by": by, "reason": reason} if by != "owner_credit" else {})
        write_event(tx, DomainEvent(event_type="obedience.training_credited", source_module="obedience", occurred_at=now, payload=payload))
        return row["id"]

    ident = apply_transition(core, write=write)
    if ident:
        decision("obedience", "A training session was credited as verified." if by != "owner_credit" else
                 "A training session cancelled by an exemption was credited as verified by the owner.", day=local_date, by=by)
    return bool(ident)


class ObedienceTasks:
    def __init__(self, core: CoreDatabase, *, user_id: str, chaster, ports: Ports, rng: random.Random | None = None) -> None:
        self._core = core
        self.user_id = user_id
        self._chaster = chaster
        # Owner, 2026-11-30: (lock_id, current Chaster task, now) -> True when the task in the slot (a lines sheet with nothing submitted)
        # stepped aside for a board task he started. Wired by the bot to lines.LineService.yield_sheet.
        self.yield_slot = None
        self._ports = ports
        self.training_first: Callable[[datetime], bool] = lambda now: False      # D299, step 5 of the program (protocol/): the extras wait
        self.toy = None              # toy_control.session.ToySessions (owner, 2026-11-17): set by the bot for the owner only
        self.toy_levels = None       # toy_control.store.ToyLevels: his own level, moved by his answer after each session
        self._toy_paused: dict[str, datetime] = {}   # row id -> when he pressed Pause (owner, 2026-11-23); a restart ends the session anyway
        self._rng = rng or random.SystemRandom()
        # Owner, 2026-11-16 (multi-wearer): DEFAULT_OWNED is the owner's inventory; an additional wearer starts with nothing and adds gear.
        self.default_owned: frozenset = DEFAULT_OWNED
        self.generic_names = False         # an additional wearer: pieces are listed by ROLE, and their own names replace the owner's items
        # Owner, 2026-11-17: another wearer's erotic tasks are only the ones the owner wrote from their limits and they approved
        # (custom_tasks/); None for the owner, whose catalogue is his own.
        self.custom = None
        self.kinks = None             # D152: kinks.service.KinkProfile of another wearer: catalogue tasks from their kink profile
        self.trust_domain: str | None = None        # owner, 2026-11-17: the check-in domain a verified task earns in (None: it earns nothing)
        # D136 (owner, 2026-12-06: "from now on Tuesdays no obedience tasks, because I wouldn't have time for that"): weekdays (Monday 0)
        # on which no daily task is planned at all, erotic or workout. Set by the wiring for the owner; empty for anyone else.
        self.task_free_weekdays: frozenset = frozenset()
        self.photos: Callable[[], bool] = lambda: True    # D162: False for a wearer whose tasks need no photo (task_photos_on)
        # D285 (owner, 2026-12-23): `(row, outcome, now)` -> why a miss is the bot's own doing, or None (system/own_fault.py).
        self.own_fault: Callable[[dict, str, datetime], str | None] = lambda row, outcome, now: None
        self.day_out: Callable[[str, str], bool] = lambda local_date, asked_at: False      # D315: they had said they would be out that day
        self.optional_weekdays: frozenset = frozenset()   # D137: weekdays with an optional erotic task (owner: Monday, Thursday)
        # D254 (owner's ratchet, step 6 "one more obedience task every day"): the ratchet's step; from 6 the optional task comes every day
        # and is mandatory. Set by the wiring.
        self.ratchet_level = lambda: 0
        self.screenshots = False          # D199: a screenshot of his workout app counts for a training session (set by the wiring for the owner)
        # D255 (owner, 2026-12-20, idea 11): `(now) -> bool`, training-only mode is running (he is unlocked). Sessions then come here in a DM,
        # a screenshot of his workout app verifies them, and a missed one costs nothing. Set by the wiring.
        self.unlocked_training: Callable[[datetime], bool] = lambda now: False

    # ------------------------------------------------------------------ plan and start

    def tick(self, now: datetime) -> None:
        if self._ports.in_exemption():
            self._cancel_open(now, "exemption")
            self._end_training_in_exemption(now)
            # Live, 2026-12-04: a 24-hour exemption (a PE class) covered his whole leg day, and nothing planned it. A training session needs no
            # cage (owner, 2026-11-15), so it is still given; still in the exemption at its deadline, it is cancelled quietly as before.
            self._plan(now, training_only=True)
            self._start_due(now, training_only=True)
            self.poll(now)                         # owner, 2026-11-15: a training session needs no cage, so its proof is still read
            return
        if self._unlocked_training(now):
            if self._ports.training_tick is not None and self._ports.feature_on("workouts"):
                try:
                    self._ports.training_tick(now)
                except Exception:
                    log_pass_failure(logger, "The training plan's pass failed; tasks go on.")
            self._plan(now, training_only=True)
            self._start_due(now, training_only=True)
            self.poll(now)
            return
        if self._ports.training_tick is not None and self._ports.feature_on("workouts"):
            try:
                self._ports.training_tick(now)
            except Exception:
                log_pass_failure(logger, "The training plan's pass failed; tasks go on.")
        self._plan(now)
        self._plan_optional(now)
        self._plan_door(now)
        self._prep_notice(now)
        self._start_due(now)
        try:
            self._take_lost_answer(now)
        except Exception:
            log_pass_failure(logger, "Whether the alone question was answered already could not be read; tasks go on.")
        self.poll(now)
        try:
            self._remind_moved(now)
        except Exception:
            log_pass_failure(logger, "The moved-workout reminder pass failed; tasks go on.")

    def _plan(self, now: datetime, *, training_only: bool = False) -> None:
        day = self._ports.today(now)
        if self._row_for(day) is not None or self._ports.paused(now) or day.weekday() in self.task_free_weekdays:
            return
        workouts_on, erotic_on = self._ports.feature_on("workouts"), self._ports.feature_on("erotic_tasks")
        early = workouts_on and self._ports.workout_time is not None and self._ports.workout_time(now) and self._training_today(day)
        if not early and not self._ports.free_time(now):
            return
        moments = self._moments(now, self._ports.workout_time if early else self._ports.free_time)
        if not moments:
            return
        training = self._ports.training(day) if self._ports.training is not None and workouts_on else None
        if training is None and (training_only or not erotic_on):
            return                                  # owner, 2026-11-16 (features/): erotic tasks off and no training session today
        if training is None and self._ports.task_time is not None:
            moments = self._moments(now, self._ports.task_time)        # D161: only while they are alone; no such time left today: no task
            if not moments:
                return
        if training is not None:
            # Work queue Q4c: a training day's task is the plan's session, given at the start of free time so the whole evening is his.
            planned, task, details = moments[0], Task(training.key, training.text, "workout"), training.details
        else:
            # Owner, 2026-11-15: the task itself is chosen only when he answers "Are you alone right now?" (ASK_KEY until then).
            planned, task, details = self._rng.choice(moments), Task(ASK_KEY, "", "erotic"), None
        row_id = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, details) "
                       "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
                       (row_id, self.user_id, day.isoformat(), task.key, task.text, _iso(planned), _iso(now), details))

        apply_transition(self._core, write=write)
        decision("obedience", "Today's obedience task was planned.", day=day.isoformat(), task=task.key, planned_at=_iso(planned))

    def _training_today(self, day: date) -> bool:
        """Read-only (D172): the plan has a session that day."""
        plan = getattr(self, "training", None)
        try:
            return plan is not None and plan.is_training_day(day)
        except Exception:
            logger.exception("Whether today is a training day could not be read; the session comes in free time.")
            return False

    def _fits(self, row: dict) -> Callable[[datetime], bool]:
        """When this task may be out: a training session of another wearer the whole day, anything else in free time."""
        return self._ports.workout_time if row.get("details") and self._ports.workout_time is not None else self._ports.free_time

    def day_still_open(self, now: datetime, *, workouts: bool) -> bool:
        """D299: today's training session (without a plan: today's own task) is still to be done, or was not done. Off, moved or never planned is
        no reason to wait."""
        rows = [r for r in self._todays(now) if (r["catalog_key"].startswith("training:") and not r["catalog_key"].startswith("training:short:")
                                                 if workouts else r.get("slot") == 0)]
        return any(r["status"] in ("planned", "asking", "assigned", "failed") for r in rows)

    def program_slot(self, day: date, minutes: int, now: datetime) -> datetime | None:
        """D299: the latest moment of `day` (today) at which a program task of `minutes` still fits with its photo hour, in the hours their tasks
        may come. None when none is left."""
        moments = [at for at in self._moments(now, self._ports.task_time or self._ports.free_time)
                   if (self._ports.task_time or self._ports.free_time)(at + timedelta(minutes=minutes) + PHOTO_DEADLINE)]
        return moments[-1] if moments and self._ports.today(now) == day else None

    def _moments(self, now: datetime, fits: Callable[[datetime], bool]) -> list[datetime]:
        """Today's moments, 15 minutes apart, at which a task may come with its photo hour still inside."""
        out, at, day = [], now + PLAN_STEP, self._ports.today(now)
        while self._ports.today(at) == day:
            if fits(at) and fits(at + PHOTO_DEADLINE):
                out.append(at)
            at += PLAN_STEP
        return out

    def day_is_free(self, now: datetime) -> bool:
        """Read-only (D311): today has no daily task yet, and one may come."""
        day = self._ports.today(now)
        return (self._row_for(day) is None and not self._ports.paused(now) and not self._ports.in_exemption()
                and day.weekday() not in self.task_free_weekdays)

    def plan_today(self, now: datetime) -> bool:
        """D311: today's task is planned now if it can be. True when one is waiting."""
        self._plan(now)
        row = self._row_for(self._ports.today(now))
        return row is not None and row["status"] == "planned"

    def replan_today(self, now: datetime) -> bool:
        """D161: the hours they are alone changed. Today's task, while it is only planned and outside them, moves to a moment inside; without
        one left it comes off with no consequence. True when it moved."""
        fits, row = self._ports.task_time, self._row_for(self._ports.today(now))
        if (fits is None or row is None or row["status"] != "planned" or row["catalog_key"] != ASK_KEY
                or (fits(_parse_iso(row["planned_at"])) and fits(_parse_iso(row["planned_at"]) + PHOTO_DEADLINE))):
            return False
        moments = self._moments(now, fits)
        if not moments:
            self._close(row, "skipped", "no_free_slot", now)
            decision("obedience", "Today's task came off: no time alone is left today; no consequence.")
            return False
        at = self._rng.choice(moments)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET planned_at = ? WHERE id = ? AND status = 'planned'", (_iso(at), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_moved", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "was": row["planned_at"], "planned_at": _iso(at)}))
            return bool(done)

        moved = apply_transition(self._core, write=write)
        if moved:
            decision("obedience", "Today's task moved into the time they are alone.", planned_at=_iso(at))
        return bool(moved)

    def stop_today(self, now: datetime) -> bool:
        """D161: a safeword. Every open task of today comes off as a health or safety need: taken back in Chaster, no consequence."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status IN ('planned', 'asking', 'assigned') "
                                                  "AND local_date <= ?", (self.user_id, self._ports.today(now).isoformat()))]
        return self._off_for_health(rows, now)

    def _off_for_health(self, rows: list[dict], now: datetime) -> bool:
        ended = False
        for row in rows:
            if self._close(row, "cancelled", "health_or_safety", now):
                ended = True
                try:
                    self._take_back(row)
                except Exception:
                    logger.exception("The task could not be taken back in Chaster after a safeword; it is already closed here.")
        return ended

    def _session_not_given(self, day: date):
        """Today's session that has no row yet, or None."""
        return self._ports.training(day) if self._ports.training is not None and self._ports.feature_on("workouts") and self._training_today(day) else None

    def can_rest(self, now: datetime) -> bool:
        """D178, read-only: today has a session that isn't decided yet."""
        day = self._ports.today(now)
        row = self._row_for(day)
        if row is None:
            return self._training_today(day) and self._ports.feature_on("workouts")
        return str(row["catalog_key"]).startswith("training:") and row["status"] in ("planned", "asking", "assigned")

    def rest_today(self, now: datetime) -> bool:
        """D174: they say they are hurt or ill on a training day. Today's session is off as a health need, also when it hasn't been given yet. False when
        today has no open session."""
        day = self._ports.today(now)
        row = self._row_for(day)
        if row is None:
            training = self._session_not_given(day)
            if training is None:
                return False
            row_id = str(uuid.uuid4())
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, details) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
                (row_id, self.user_id, day.isoformat(), training.key, training.text, _iso(now), _iso(now), training.details)))
        elif not str(row["catalog_key"]).startswith("training:") or row["status"] not in ("planned", "asking", "assigned"):
            return False
        decision("obedience", "Today's workout is off: the wearer is hurt or ill; no consequence.", day=day.isoformat())
        return self._off_for_health([self._row_for(day)], now)

    def move_offer(self, now: datetime) -> OutgoingMessage | None:
        """D174: "I don't have time for the workout today": the same choice as "I have plans", in words that fit. None without an open session today."""
        row = self._row_for(self._ports.today(now))
        if (row is None or not str(row["catalog_key"]).startswith("training:") or row["status"] not in ("planned", "assigned")
                or (row["deadline"] and now > _parse_iso(row["deadline"]))):
            return None
        if str(row["catalog_key"]).startswith("training:short:"):
            return OutgoingMessage(text="Today's session is optional, so leave it out. No consequence.")
        lead = "It's about half an hour. " if self.generic_names else ""          # the owner's own sessions are longer
        if row["deadline"]:
            lead += f"You have until {self._ports.local_clock(_parse_iso(row['deadline']))}. "
        return OutgoingMessage(
            text=self._honest_day(f"{lead}If today really leaves no room for it, I move it: no consequence, {PAUSED_DAY}. "
                                  f"{moved_line(self._landing(row))}", now),
            actions=(ActionSpec(action_id=f"obedience:move:{row['id']}", label="Move it"),))

    day_spoiled: Callable[[date], bool] | None = None      # (local day) -> it can no longer be clean (system/plans_wiring.py)

    def _honest_day(self, text: str, now: datetime) -> str:
        """The paused-day promise only while today can still keep it. Unreadable: the conditional promise stays."""
        try:
            spoiled = self.day_spoiled is not None and self.day_spoiled(self._ports.today(now))
        except Exception:
            logger.exception("Whether today can still be a paused day could not be read.")
            spoiled = False
        if not spoiled:
            return text
        return (text.replace(f"No consequence: the task comes off, {PAUSED_DAY}", f"The task itself costs nothing and comes off, but {SPOILED_DAY}")
                .replace(f"No consequence: {PAUSED_DAY}", f"The workout itself costs nothing, but {SPOILED_DAY}")
                .replace(f"no consequence, {PAUSED_DAY}", f"that itself costs nothing, but {SPOILED_DAY}"))

    def _ratchet_extra(self) -> bool:
        try:
            return self.ratchet_level() >= 6
        except Exception:
            log_fallback(logger, "The ratchet step could not be read; the optional task stays optional.")
            return False

    def _plan_optional(self, now: datetime) -> None:
        """D137: the optional erotic task of an optional weekday (slot OPTIONAL_SLOT), at a random moment of free time, asked like any task."""
        day = self._ports.today(now)
        if ((day.weekday() not in self.optional_weekdays and not self._ratchet_extra()) or day.weekday() in self.task_free_weekdays or self._ports.paused(now)
                or not self._ports.free_time(now) or not self._ports.feature_on("erotic_tasks")):
            return
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND slot = ?",
                            (self.user_id, day.isoformat(), OPTIONAL_SLOT)) is not None:
                return
        moments = self._moments(now, self._ports.task_time or self._ports.free_time)
        if not moments:
            return
        planned, row_id = self._rng.choice(moments), str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> bool:
            return bool(tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) "
                                   "VALUES (?, ?, ?, ?, '', ?, 'planned', ?, ?)",
                                   (row_id, self.user_id, day.isoformat(), ASK_KEY, _iso(planned), _iso(now), OPTIONAL_SLOT)).rowcount)

        if apply_transition(self._core, write=write):
            decision("obedience", "An optional task was planned.", day=day.isoformat(), planned_at=_iso(planned))

    def _todays(self, now: datetime) -> list[dict]:
        with self._core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND local_date = ? ORDER BY slot",
                                                  (self.user_id, self._ports.today(now).isoformat()))]

    def _pick_door(self, day: date) -> Task | None:
        """D271: a DOOR_KEYS task from an area they love or like, with gear they own; not one of the last REPEAT_DAYS days when another is left."""
        if self.kinks is None:
            return None
        owned = effective(self.owned_gear())
        fits = [k for k in self.kinks.fitting(owned, ALONE) if k.key in DOOR_KEYS]
        if not fits:
            return None
        since = (day - timedelta(days=REPEAT_DAYS)).isoformat()
        with self._core.transaction() as tx:
            recent = {r["catalog_key"] for r in tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date >= ?",
                                                             (self.user_id, since))}
        fresh = [k for k in fits if k.key not in recent] or fits
        pick = self._rng.choices(fresh, [self.kinks.weight(k) for k in fresh])[0]
        return Task(pick.key, self.personalize(pick.text), "erotic")

    def _file_door(self, slot: int, planned: datetime, now: datetime) -> dict | None:
        import json
        day, row_id = self._ports.today(now), str(uuid.uuid4())
        task = self._pick_door(day)
        if task is None:
            return None
        stored = json.dumps({DISCREET: {"key": task.key, "text": task.text, "note": ""}})

        def write(tx: Transaction, _s: object) -> bool:
            return bool(tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot, "
                                   "anytime, prepared) VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, 1, ?)",
                                   (row_id, self.user_id, day.isoformat(), ASK_KEY, task.text, _iso(planned), _iso(now), slot, stored)).rowcount)

        if not apply_transition(self._core, write=write):
            return None
        decision("obedience", "A closed-door task was planned.", day=day.isoformat(), task=task.key, planned_at=_iso(planned))
        return self._row(row_id)

    def _plan_door(self, now: datetime) -> None:
        """D271: the day's one closed-door offer, inside their own hours, when no time alone is left today and nothing else is open."""
        if (self._ports.door_time is None or not self._ports.only_alone(now) or self._ports.paused(now) or not self._ports.feature_on("erotic_tasks")
                or self._ports.today(now).weekday() in self.task_free_weekdays):
            return
        rows = self._todays(now)
        if any(r["slot"] in DOOR_SLOTS or r["mode"] == ALONE or r["status"] in ("planned", "asking", "assigned", "submitted") for r in rows):
            return
        fits = self._ports.door_time()
        if not fits(now) or self._ports.alone_until(now) is not None or self._moments(now, self._ports.task_time or self._ports.free_time):
            return
        moments = self._moments(now, fits)
        if moments:
            self._file_door(DOOR_SLOT, self._rng.choice(moments), now)

    def door_now(self, now: datetime) -> OutgoingMessage | str | None:
        """D271 (owner, 2026-12-22): they ask for a task while they aren't alone. The day's
        closed-door offer comes now, or one more. None when this isn't their case (no hours alone set, alone now or later today, none fits)."""
        if (self._ports.door_time is None or not self._ports.only_alone(now) or not self._ports.feature_on("erotic_tasks")
                or self._ports.alone_until(now) is not None or self._moments(now, self._ports.task_time or self._ports.free_time)):
            return None
        if self._ports.in_exemption() or self._ports.paused(now):
            return "Not now: tasks are paused (an exemption, a health break or a vacation)."
        rows = self._todays(now)
        row = next((r for r in rows if r["slot"] in DOOR_SLOTS and r["status"] in ("planned", "asking") and r["mode"] is None), None)
        if row is None:
            out = next((r for r in rows if r["status"] in ("planned", "asking", "assigned")), None)
            if out is not None:
                return (f"{named[0].upper()}{named[1:]} is still open. Finish that first, then ask me again." if (named := task_name(out)) is not None
                        else "Today's task is still open. Finish that first, then ask me again.")
            used = {r["slot"] for r in rows}
            free = next((s for s in DOOR_SLOTS if s not in used), None)
            if free is None:
                return "You've had both extra tasks today. Ask me again tomorrow."
            row = self._file_door(free, now, now)
            if row is None:
                return None
        if row["status"] == "planned":
            def write(tx: Transaction, _s: object) -> bool:
                done = tx.execute("UPDATE obedience_tasks SET status = 'asking', asked_at = ? WHERE id = ? AND status = 'planned'",
                                  (_iso(now), row["id"])).rowcount
                if done:
                    write_event(tx, DomainEvent(event_type="obedience.alone_asked", source_module="obedience", occurred_at=now,
                                                payload={"obedience_task_id": row["id"]}))
                return bool(done)

            apply_transition(self._core, write=write)
            decision("obedience", "A closed-door task was offered because the wearer asked for a task.", day=row["local_date"])
        text, actions = self._ask_card(row, now)
        return OutgoingMessage(text=text, actions=actions)

    def today_open(self, now: datetime) -> bool:
        """Read-only: today's task is not out yet (none planned, or only planned), so an extra training session may still take its place."""
        row = self._row_for(self._ports.today(now))
        return row is None or row["status"] == "planned"

    def take_training_today(self, now: datetime, *, unanswered_ask: bool = False) -> bool:
        """Bug fix 2026-11-16: "Today" for the short session came after today's task was planned (an erotic one). A task still only planned
        (not asked, not in Chaster) becomes the training session. True when it was switched. With `unanswered_ask` (D130, Claude's
        `training-today`) also an "Are you alone right now?" he has not answered yet: the question is withdrawn."""
        day = self._ports.today(now)
        row = self._row_for(day)
        if row is None or not self.can_take_training(row, unanswered_ask=unanswered_ask) or self._ports.training is None \
                or not self._ports.feature_on("workouts"):
            return False
        training = self._ports.training(day)
        if training is None:
            return False

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET catalog_key = ?, text = ?, details = ?, planned_at = ?, status = 'planned', asked_at = NULL "
                              "WHERE id = ? AND (status = 'planned' OR (status = 'asking' AND catalog_key = ? AND mode IS NULL AND ?))",
                              (training.key, training.text, training.details, _iso(min(now + PLAN_STEP, _parse_iso(row["planned_at"]))),
                               row["id"], ASK_KEY, 1 if unanswered_ask else 0)).rowcount
            if done and row["status"] == "asking":
                write_event(tx, DomainEvent(event_type="obedience.task_replaced", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "from": ASK_KEY, "to": training.key}))
            return bool(done)

        switched = bool(apply_transition(self._core, write=write))
        if switched:
            decision("obedience", "Today's task became the training session.", task=training.key, was=row["status"])
        return switched

    @staticmethod
    def can_take_training(row: dict | None, *, unanswered_ask: bool = False) -> bool:
        """Read-only: today's task can still become a training session (only planned, or an unanswered alone question)."""
        if row is None:
            return False
        return row["status"] == "planned" or (unanswered_ask and row["status"] == "asking" and row["catalog_key"] == ASK_KEY and not row.get("mode"))

    def today_row(self, now: datetime) -> dict | None:
        """Read-only: today's task row, or None."""
        return self._row_for(self._ports.today(now))

    def _pick(self, day: date, mode: str = ALONE, owned: frozenset | None = None, *, erotic_only: bool = False, room: int | None = None) -> Task:
        task = self._pick_raw(day, mode, owned, erotic_only=erotic_only, room=room)
        return _replace(task, text=self.personalize(task.text)) if task is not None else task

    def labels(self) -> dict[str, str]:
        """The wearer's own names for their pieces (`gear add <piece> as <name>`)."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT gear, label FROM obedience_gear WHERE user_id = ? AND owned = 1 AND label IS NOT NULL AND label <> ''",
                                (self.user_id,))
        return {r["gear"]: r["label"] for r in rows}

    def personalize(self, text: str) -> str:
        """A task text with the wearer's own names for their toys in place of the owner's items (nothing changes without a label)."""
        try:
            labels = self.labels()
        except Exception:
            logger.exception("The gear names could not be read; the catalogue names are used.")
            return text
        for gear, label in labels.items():
            for variant in NAME_VARIANTS.get(gear, ()):
                text = text.replace(variant, label)
        return text

    def gear_name(self, gear: str) -> str:
        """Read-only (D160): how this wearer sees a piece (their own name, else its role or the owner's item)."""
        return self._gear_name(gear, self.labels())

    def _gear_name(self, gear: str, labels: dict[str, str] | None = None) -> str:
        name = (labels or {}).get(gear)
        return name or (ROLE[gear] if self.generic_names else GEAR[gear])

    def _pick_background(self, day: date) -> Task | None:
        """D231: a task he wears while doing other things (BACKGROUND_KEYS), only with gear he owns, not one from the last REPEAT_DAYS days
        when another is left. None when none fits his gear: the full version is picked instead."""
        owned = effective(self.owned_gear())
        fits = [t for t in EXTRAS if t.key in BACKGROUND_KEYS and t.needs <= owned]
        if not fits:
            return None
        since = (day - timedelta(days=REPEAT_DAYS)).isoformat()
        with self._core.transaction() as tx:
            recent = {r["catalog_key"] for r in tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date >= ? AND local_date < ?",
                                                             (self.user_id, since, day.isoformat()))}
        task = self._rng.choice([t for t in fits if t.key not in recent] or fits)
        return _replace(task, text=self.personalize(task.text))

    def _pick_raw(self, day: date, mode: str = ALONE, owned: frozenset | None = None, *, erotic_only: bool = False, room: int | None = None) -> Task:
        """Workout about one day in four; otherwise the plug ladder (never two days running: a rest day between plug sessions), a composed
        pose task, or one of the extras. Nothing used in the last REPEAT_DAYS days, never yesterday's main gear, only gear he owns, and only
        tasks that suit `mode` (alone: the full versions; discreet: quiet and short)."""
        owned = effective(self.owned_gear() if owned is None else owned)
        if self.custom is not None:
            return self._pick_custom(day, mode, owned, room)
        carried = self._carried(day, mode)
        if carried is not None:
            return carried
        since = (day - timedelta(days=REPEAT_DAYS)).isoformat()
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT local_date, catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date >= ? "
                                                  "AND local_date < ?", (self.user_id, since, day.isoformat()))]
        avoided_keys, avoided = self._avoided(day)
        comeback = (day - timedelta(days=AVOID_REPEAT_DAYS)).isoformat()
        # An avoided task may come back after AVOID_REPEAT_DAYS (unless it was given again since and done).
        banned = {r["catalog_key"] for r in rows if not (r["catalog_key"] in avoided_keys and r["local_date"] < comeback)}
        yesterday = (day - timedelta(days=1)).isoformat()
        yesterday_gear = set().union(*(gear_of(r["catalog_key"]) for r in rows if r["local_date"] == yesterday)) if rows else set()
        workouts = [t for t in WORKOUTS if suits(t, owned, mode)]
        workout_share = min(1.0, WORKOUT_SHARE * (AVOID_WEIGHT if "workout" in avoided else 1.0))
        # Owner, 2026-11-16 22:40: the extra erotic task (slot 1) drew "calf raises with the bar"; an extra task is erotic only.
        if not erotic_only and self._rng.random() < workout_share and "workout" not in yesterday_gear and self._ports.feature_on("workouts"):
            workouts = [t for t in workouts if not (gear_of(t.key) - {"workout"}) & yesterday_gear] or workouts
            return self._rng.choice([t for t in workouts if t.key not in banned] or workouts)
        # Owner, 2026-11-28: about half of erotic days are a training session (prostate, riding, deepthroat), the least recent track first.
        if mode == ALONE and self._rng.random() < self._track_share():
            session = self.track_task(day, owned, yesterday_gear)
            if session is not None:
                return session
        roll = self._rng.random()
        if roll < min(0.5, LADDER_SHARE * (AVOID_WEIGHT if "plug" in avoided else 1.0)) and "plug" not in yesterday_gear:
            plug = self.ladder_task(owned)
            if plug is not None:
                return plug
        verified = self._verified_keys()

        def unlocked(task: Task) -> bool:
            return not task.after or sum(1 for k in verified if k.startswith(task.after[0])) >= task.after[1]

        back_blind_ok = sum(1 for k in verified if "cuffs_back" in k) >= BACK_BLIND_AFTER
        from obedience.tracks import TRACK_REPLACES
        extras = [t for t in EXTRAS if suits(t, owned, mode) and unlocked(t) and t.key not in TRACK_REPLACES]
        fresh = [t for t in extras if t.key not in banned and not gear_of(t.key) & yesterday_gear]
        # Composed tasks most days; the fixed extras get a fair share, more of it when new gear unlocked many of them.
        if roll < 0.8 - 0.02 * len(fresh):
            composed = compose(self._rng, banned, yesterday_gear, owned, mode, back_blind_ok=back_blind_ok, avoided=avoided)
            if composed is not None:
                return composed
        if fresh:
            weights = [AVOID_WEIGHT if task_parts(t.key) & avoided else 1.0 for t in fresh]
            return self._rng.choices(fresh, weights=weights)[0] if avoided else self._rng.choice(fresh)
        return (compose(self._rng, banned, yesterday_gear, owned, mode) or compose(self._rng, set(), set(), owned, mode)
                or (self._rng.choice(extras) if erotic_only and extras else self._rng.choice(workouts)))

    def _pick_custom(self, day: date, mode: str, owned: frozenset, room: int | None = None) -> Task:
        """Another wearer (owner, 2026-11-17): only their approved tasks that suit the mode and their gear, not one used in the last
        REPEAT_DAYS days when another is left, never yesterday's. D163: what they love comes most, not two days from the same area when another is
        left, and only what fits into `room`, the minutes they are still alone. With none (all rejected later, or the gear for them removed): CUSTOM_FALLBACK,
        which needs nothing and shows only what their spot checks already show."""
        since = (day - timedelta(days=REPEAT_DAYS)).isoformat()
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT local_date, catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date >= ? AND local_date < ?",
                                (self.user_id, since, day.isoformat()))
        recent = {r["catalog_key"] for r in rows}
        yesterday = {r["catalog_key"] for r in rows if r["local_date"] == (day - timedelta(days=1)).isoformat()}
        fits = [Task(t.key, t.text, "erotic", t.needs, t.modes) for t in self.custom.approved()
                if mode in t.modes and t.needs <= owned and t.key not in yesterday]
        weights = {t.key: 4 for t in fits}        # written for them and approved by them
        if self.kinks is not None:                # D152: the shared catalogue, only areas they love or like, their gear, never a rejected one
            try:
                for k in self.kinks.fitting(owned, mode):
                    if k.key not in yesterday:
                        fits.append(Task(k.key, k.text, "erotic", self.kinks.gear_for(k, owned), k.modes))
                        weights[k.key] = self.kinks.weight(k)
            except Exception:
                logger.exception("The kink catalogue could not be read; their own tasks only.")
        if room is not None:
            fits = [t for t in fits if task_minutes(t.text) + 5 + CLEAR_UP.total_seconds() / 60 <= room]
        if not fits:
            return CUSTOM_FALLBACK
        fresh = [t for t in fits if t.key not in recent] or fits
        areas = {k.rsplit(":", 1)[0] for k in yesterday if k.startswith("kink:")}
        fresh = [t for t in fresh if t.key.rsplit(":", 1)[0] not in areas] or fresh
        return self._rng.choices(fresh, [weights.get(t.key, 1) for t in fresh])[0]

    def _avoided(self, day: date) -> tuple[set[str], frozenset]:
        """(task keys, their parts) he avoided in the AVOID_DAYS before `day`: postponed ("someone's around") or failed. Never the health or
        safety button, an exemption, a missing free slot or a vote that never ended."""
        since = (day - timedelta(days=AVOID_DAYS)).isoformat()
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date >= ? AND local_date < ? "
                                "AND (status = 'failed' OR (postponed_at IS NOT NULL AND COALESCE(outcome, '') NOT IN ('health_or_safety', 'plans')))",
                                (self.user_id, since, day.isoformat()))
        keys = {r["catalog_key"] for r in rows if r["catalog_key"] and r["catalog_key"] != ASK_KEY}
        return keys, frozenset(set().union(*(task_parts(k) for k in keys)) if keys else set())

    def _track_share(self) -> float:
        from obedience.tracks import TRACK_SHARE
        return TRACK_SHARE if self.custom is None else 0.0          # another wearer's own catalogue has no tracks

    def track_task(self, day: date, owned: frozenset | None = None, yesterday_gear: set | None = None) -> Task | None:
        """Owner, 2026-11-28: the next training session: of the tracks his gear allows (and not yesterday's main gear), the one trained least
        recently; its stage from his verified sessions (STAGE_AFTER each). None when none fits."""
        from obedience.tracks import STAGE_AFTER, TRACKS
        owned = effective(self.owned_gear() if owned is None else owned)
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT catalog_key, local_date, status, outcome FROM obedience_tasks WHERE user_id = ? "
                                                  "AND (catalog_key LIKE 'track:%' OR catalog_key = 'prostate_training') AND local_date < ?",
                                                  (self.user_id, day.isoformat()))]

        def name_of(key: str) -> str:
            return "prostate" if key == "prostate_training" else key.split(":")[1]

        fits = [t for t in TRACKS if t.needs <= owned and not (set(t.uses) | (ANAL if set(t.uses) & ANAL else set())) & (yesterday_gear or set())]
        if not fits:
            return None
        last = {t.name: max((r["local_date"] for r in rows if name_of(r["catalog_key"]) == t.name), default="") for t in fits}
        track = min(fits, key=lambda t: (last[t.name], [x.name for x in TRACKS].index(t.name)))
        done = sum(1 for r in rows if name_of(r["catalog_key"]) == track.name and r["status"] == "passed" and r["outcome"] == "verified")
        stage = min(len(track.stages), done // STAGE_AFTER + 1)
        text = track.stages[stage - 1]
        if track.warm_up_gear and track.warm_up_gear in owned:
            text = f"{track.warm_up} {text}"
        note = track.dm_note
        if track.name == "prostate":
            # Owner, 2026-11-30 ("Only in prostate"): prostate training gets one add-on, cuffs half of the time (they make "hands off the
            # cage" real), else the blindfold or the collar. Behind the back too (owner, same evening: "mine don't even have a lock and it's
            # super easy to unbuckle them from each other"). Never the earphones (15 minutes at most; these sessions are longer).
            cuffs = []
            if "leather_cuffs" in owned:
                cuffs += ["wrists in the leather cuffs, buckled together in front",
                          "wrists in the leather cuffs behind your back, buckled to each other (no lock)"]
            elif "toy_cuffs" in owned:
                cuffs += ["wrists cuffed in front, key within reach", "fluffy cuffs behind your back, lever tested first"]
            others = [_variation(a, owned, ALONE) for a in ("blind", "collar") if _variation(a, owned, ALONE)]
            words = (self._rng.choice(cuffs) if cuffs and (self._rng.random() < 0.5 or not others) else
                     self._rng.choice(others) if others else None)
            if words:
                text = text.replace(". Photo", f", {words}. Photo", 1)
                if words in cuffs:
                    note = (f"{note} If the toy or anything else needs your hands, unbuckle at once; Stop and the toy's own button always "
                            "work.").strip()
        return Task(f"track:{track.name}:{stage}", text, "erotic", track.needs, ALONE_ONLY, track.uses, dm_note=note)

    def _verified_keys(self) -> list[str]:
        with self._core.transaction() as tx:
            return [r["catalog_key"] for r in tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND status = 'passed' "
                                                           "AND outcome = 'verified'", (self.user_id,))]

    def ladder_task(self, owned: frozenset | None = None) -> Task | None:
        """The next plug task on the ladder: the current rung's plug, a warm-up on the size below, the right lube, and a wearing time that grows
        with verified wears there. A plug task cancelled for health or safety sends the next one a rung back down. Only plugs in his gear list
        count; None when he has none."""
        owned = self.owned_gear() if owned is None else owned
        with self._core.transaction() as tx:
            passed = {r["catalog_key"]: r["n"] for r in tx.fetch_all(
                "SELECT catalog_key, COUNT(*) AS n FROM obedience_tasks WHERE user_id = ? AND status = 'passed' AND outcome = 'verified' "
                "AND catalog_key LIKE 'plug:%' GROUP BY catalog_key", (self.user_id,))}
            last = tx.fetch_one("SELECT catalog_key, outcome FROM obedience_tasks WHERE user_id = ? AND catalog_key LIKE 'plug:%' AND decided_at IS NOT NULL "
                                "ORDER BY decided_at DESC LIMIT 1", (self.user_id,))
        owned_keys = set(owned)
        owned = [p for p in PLUG_LADDER if p.key in owned]
        if not owned:
            return None
        index = 0
        for i, plug in enumerate(owned):
            index = i
            if passed.get(f"plug:{plug.key}", 0) < LADDER_STEP:
                break
        if last is not None and last["outcome"] == "health_or_safety" and last["catalog_key"] == f"plug:{owned[index].key}" and index > 0:
            index -= 1                                               # it hurt last time: one rung back
        rung = owned[index]
        wears = passed.get(f"plug:{rung.key}", 0)
        minutes = LADDER_MINUTES[min(wears, len(LADDER_MINUTES) - 1)]
        if rung.warm_up and rung.warm_up in owned_keys:
            warm = f" Warm up with the {GEAR_WARM_UP_NAMES.get(rung.warm_up, rung.warm_up)} for 10 minutes first."
        else:
            warm = f" Warm up with the {owned[index - 1].name} for 10 minutes first." if index > 0 else ""
        return Task(f"plug:{rung.key}", f"Your {rung.name} in, with {rung.lube}.{warm} Photo of the plug base only. "
                                         f"Keep it in {minutes} minutes.", "erotic")

    def _cancel_open(self, now: datetime, outcome: str) -> None:
        with self._core.transaction() as tx:
            # Owner, 2026-11-15: a wear exemption never cancels a training session (it needs no cage; one was lost that way).
            # Owner, 2026-11-17 00:00: a health exemption at 23:57 cancelled a task whose photo was in since 23:33. A task with its photo in
            # is done; the vote decides it, an exemption never cancels it.
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status IN ('asking', 'assigned') "
                                                  "AND catalog_key NOT LIKE 'training:%'", (self.user_id,))]
        for row in rows:
            try:
                current = self._chaster.current_task(row["lock_id"]) if row["task_id"] and not self._ports.halted() else None
                if current is not None and current.get("id") == row["task_id"]:
                    self._chaster.unassign(row["lock_id"])
            except Exception:
                logger.exception("An obedience task could not be taken back in Chaster.")
            if self._close(row, "cancelled", outcome, now, text="Your task is cancelled: a wear exemption is in force. No consequence."):
                decision("obedience", "An obedience task was cancelled by a wear exemption; no consequence.", task=row["catalog_key"])

    def _end_training_in_exemption(self, now: datetime) -> None:
        """Owner, 2026-11-15: an exemption leaves a training session due; back before the end of free time, he still does it. Only when the
        exemption still holds as its deadline (the end of the day's free time) passes is it cancelled, quietly and without consequence. A photo
        already submitted is left to the vote."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status = 'assigned' AND catalog_key LIKE 'training:%' "
                                                  "AND deadline <= ?", (self.user_id, _iso(now)))]
        for row in rows:
            try:
                current = self._chaster.current_task(row["lock_id"]) if row["task_id"] and not self._ports.halted() else None
                if current is not None and current.get("id") == row["task_id"]:
                    self._chaster.unassign(row["lock_id"])
            except Exception:
                logger.exception("A training task could not be taken back in Chaster.")
            if self._close(row, "cancelled", "exemption", now):
                decision("obedience", "A training session ran out during a wear exemption: cancelled quietly, no consequence.", task=row["catalog_key"])
                self._tell_moved(row, "your exemption covered it", now)

    def _prep_notice(self, now: datetime) -> None:
        """PREP_AHEAD before an erotic task its two versions are chosen (owner, 2026-11-16, A0), and the clean-up heads-up goes out only when
        one of them goes in his ass. Once per task; a training session gets none. Never a consequence."""
        import json
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT id, local_date, slot, planned_at FROM obedience_tasks WHERE user_id = ? AND status = 'planned' AND catalog_key = ? "
                                                  "AND prepared IS NULL AND planned_at <= ? AND planned_at > ?",
                                                  (self.user_id, ASK_KEY, _iso(now + PREP_AHEAD), _iso(now)))]
        # Bug fix 2026-11-18 (live): the heads-up went out with no lock (the day after a release), for a task that could never be put in Chaster.
        # Without a lock, or while halted, it waits; the task itself waits the same way and is skipped without consequence when free time ends.
        if rows and (self._ports.halted() or self._ports.lock_id(now) is None):
            return
        for row in rows:
            day = date.fromisoformat(row["local_date"])
            at = max(now, _parse_iso(row["planned_at"]))
            room, only_alone = self._room(at), self._ports.only_alone(at)
            fit = {} if room is None else {"room": room}
            picks = {m: (self._pick(day, m, erotic_only=True, **fit) if row.get("slot") in (1, OPTIONAL_SLOT) else self._pick(day, m, **fit))
                     for m in (ALONE, DISCREET)}
            anal = [m for m, t in picks.items() if uses_anal(t.text)]
            if only_alone and ALONE in anal:
                anal = [ALONE, DISCREET]                                # there is no other version: it does use one
            stored = json.dumps({m: {"key": t.key, "text": t.text, "note": t.dm_note} for m, t in picks.items()})

            def write(tx: Transaction, _s: object, r=row) -> None:
                if tx.execute("UPDATE obedience_tasks SET prepared = ? WHERE id = ? AND prepared IS NULL", (stored, r["id"])).rowcount and anal:
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:prep:{r['id']}", now=now,
                                           text=PREP_TEXT.format(certainty="uses" if len(anal) == 2 else "may use"))

            apply_transition(self._core, write=write)
            decision("obedience", "Today's task versions chosen at the heads-up.", alone=picks[ALONE].key, discreet=picks[DISCREET].key,
                     heads_up=bool(anal))

    def _start_due(self, now: datetime, *, training_only: bool = False) -> None:
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status IN ('planned', 'asking') AND planned_at <= ?"
                                                  + (" AND catalog_key LIKE 'training:%'" if training_only else ""), (self.user_id, _iso(now)))]
        for row in rows:
            try:
                self._start(row, now)
            except Exception:
                logger.exception("An obedience task could not start; it is retried.")

    def _start(self, row: dict, now: datetime) -> bool:
        """True when the task is in Chaster now."""
        anytime = bool(row.get("anytime"))                              # the owner's one-time exception to free time (migration 078)
        # Owner, 2026-11-16 23:00: no timer on "Are you alone right now?". Once asked, he may answer (and do the task) even in quiet hours;
        # still unanswered when the day ends = a missed task.
        asked = row["catalog_key"] == ASK_KEY and row["status"] == "asking"
        if (asked and row.get("mode") is None and self._ports.today(now).isoformat() != row["local_date"] and (
                row.get("slot") in DOOR_SLOTS or row.get("slot") == OPTIONAL_SLOT and not self._ratchet_extra())):
            if self._close(row, "skipped", "optional_not_taken", now):
                decision("obedience", "The optional task was not taken; no consequence.", day=row["local_date"])
            return False
        if asked and row.get("mode") is None and self._ports.today(now).isoformat() != row["local_date"] and not self._ports.paused(now):
            if self._own_fault(row, "unanswered", now):
                return False
            if self.day_out(row["local_date"], row["planned_at"]):
                if self._close(row, "skipped", "no_free_slot", now):
                    decision("obedience", "The alone question came on a day the wearer had said they would be out; no consequence.", day=row["local_date"])
                return False
            if self._close(row, "failed", "unanswered", now):
                self._ports.raise_failure(row, "unanswered", now)
                decision("obedience", "The alone question was still unanswered at midnight: a missed task.", day=row["local_date"])
            return False
        if (self._ports.today(now).isoformat() != row["local_date"] or (not anytime and not asked and not self._fits(row)(now + PHOTO_DEADLINE))
                or self._ports.paused(now)):
            if self._close(row, "skipped", "no_free_slot", now) and not self._ports.paused(now):   # the free time is over: no task today, no consequence
                self._tell_moved(row, "no free time was left", now)
            return False
        if row["catalog_key"].startswith(PROGRAM) and now > _parse_iso(row["planned_at"]) + PROGRAM_START_BY:
            self._close(row, "skipped", "no_free_slot", now)            # D299: the slot stayed taken, so it moves to another day, never missed
            return False
        if asked and row.get("mode") is None:
            # Live, 2026-12-17: an optional task's unanswered alone question was told "Today's task is waiting" once the day's other
            # task went into Chaster, and on every pass it could push a lines sheet aside. Chaster matters only once he answers.
            return False                                                # waits for his answer (no timer since 2026-11-16)
        lock_id = self._ports.lock_id(now)
        current = self._chaster.current_task(lock_id) if lock_id is not None and not self._ports.halted() else None
        if (current is not None and not self._ports.slot_taken() and self.yield_slot is not None
                and self.yield_slot(lock_id, current, now)):
            # Owner, 2026-11-30 ("make it go ahead of the lines"): a waiting lines sheet stepped aside for a board task. Live, 2026-12-01: a
            # daily task (a training make-up) waited behind an unwritten sheet until it would have been skipped, so undone lines quietly
            # cancelled a mandatory task. Every daily task goes ahead of a sheet with no photo yet.
            current = None
        if lock_id is None and row.get("details") and str(row["catalog_key"]).startswith("training:") and self._unlocked_training(now):
            return self._give_unlocked(row, now)
        if lock_id is None or self._ports.halted() or self._ports.slot_taken() or current is not None:
            if lock_id is not None and not self._ports.halted():
                # Live, 2026-11-30: a board task he started waited silently (2026-12-01: any daily task). Chaster holds one task at a time.
                what = "Your board task" if row.get("slot") == 2 else "Today's task"
                def tell(tx: Transaction, _s: object) -> None:
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:waiting:{row['id']}", now=now,
                                           immediate=True, text=(f"{what} is waiting: Chaster holds one task at a time, and another one "
                                                                 "(a check, or a sheet whose photo is already sent) is in it now. It goes in as soon "
                                                                 "as that one is done, and its time starts then."))
                apply_transition(self._core, write=tell)
            return False                                                # tried again next pass
        key, text, mode, note = row["catalog_key"], row["text"], row.get("mode"), (PROGRAM_NOTE if row["catalog_key"].startswith(PROGRAM) else "")
        if key == ASK_KEY:
            if row["status"] == "planned":
                self._ask(row, now)
                return False
            prepared, room = self._prepared(row, mode), self._room(now) if mode == ALONE else None
            if room is not None and room < LEAST_ROOM:                  # answered at the very end of their time alone
                if self._close(row, "skipped", "no_free_slot", now, text="There's too little time left while you're alone, so there's no task today."):
                    decision("obedience", "The alone question was answered too late for a task; no consequence.", minutes_left=room)
                return False
            if prepared is not None and room is not None and task_minutes(prepared.text) + 5 + CLEAR_UP.total_seconds() / 60 > room:
                prepared = None
            fit = {} if room is None else {"room": room}
            full = ALONE if mode == BUSY else mode                       # D231: with no wear task for his gear, the full version
            task = (self._pick_background(self._ports.today(now)) if mode == BUSY else None) or prepared or (
                self._pick(self._ports.today(now), full, erotic_only=True, **fit) if row.get("slot") in (1, OPTIONAL_SLOT)
                else self._pick(self._ports.today(now), full, **fit))
            key, text, note = task.key, task.text, task.dm_note
        photos = self.photos()
        if not photos:
            text = NO_PHOTO_FALLBACK if key == CUSTOM_FALLBACK.key else without_photo(text)
        brief = (text if row.get("details") else chaster_brief(text))[:200]        # training texts are brief already
        task_id = self._chaster.assign(lock_id, brief) if photos else self._chaster.assign(lock_id, brief, photo=False)
        deadline = now + PHOTO_DEADLINE + timedelta(minutes=task_minutes(text))   # owner, 2026-11-16 (A0): the task's own time + 1 hour
        if row.get("details"):                                          # a training session: the log photo is due by the end of free time
            at = now + PHOTO_DEADLINE
            fits = self._fits(row)
            while self._ports.today(at + PLAN_STEP).isoformat() == row["local_date"] and fits(at + PLAN_STEP):
                at += PLAN_STEP
            if self._ports.task_time is not None:                       # D161: free time may have a gap (alone by day, the work day's end later)
                later = at + PLAN_STEP
                while self._ports.today(later).isoformat() == row["local_date"]:
                    at, later = (later if fits(later) else at), later + PLAN_STEP
            deadline = at
        alone_until = self._ports.alone_until(now) if mode == ALONE and not row.get("details") else None
        if alone_until is not None:
            deadline = min(deadline, alone_until - CLEAR_UP)
        full = False
        if row.get("details"):
            how = f"When you're done, in Chaster: {text}" if photos else "When you're done, say so here or mark it as done in Chaster."
            if photos and self.screenshots and key.startswith("training:"):
                how = f"{how}\n{SCREENSHOT_LINE}"
            message = (f"Today's training:\n{row['details']}\n{how}\nDue by {self._ports.local_clock(deadline)}. "
                       f"{STOP_LINE}")
            actions = ()        # owner, 2026-11-29: no health button on the card ("I just don't need to be tempted"); see HEALTH_AFTERWARDS
        else:
            version = "" if self._ports.only_alone(now) else {ALONE: "the full version, you're alone", DISCREET: "a discreet version",
                                                              BUSY: "one to wear while you do other things"}.get(mode, "")
            what = (("Your exam" if key.startswith("kneel:exam:") else "Your program task") if key.startswith(PROGRAM) else "Your board task" if row.get("slot") == 2 else "Your task from Claude" if row.get("slot") == CLAUDE_SLOT else
                    "Your punishment" if row.get("slot") == PUNISH_SLOT else "Your closed-door task" if row.get("slot") in DOOR_SLOTS else "Your task for today")
            head = f"{what} is in Chaster now ({version}):" if version else f"{what} is in Chaster now:"
            erotic = not key.startswith(("workout_", "board:")) or key.startswith("board:e:")
            # Owner, 2026-11-16 (A0b): the standing reminders in full at most once a week; a restraint task always keeps one short line.
            full = erotic and self._reminder_due(now)
            extra = safety_notes(text) if full else (RESTRAINT_SHORT if is_restraint(text) else "")
            if PHOTO_BEHIND in text:
                note = f"{note} {PHOTO_HOW}".strip()
            by = self._ports.local_clock(deadline)
            due = f"Photo with Chaster's code by {by}." if photos else f"When you've done it, say so here or mark it as done in Chaster, by {by}. No photo: I take your word for it."
            message = (f"{head}\n{text}\n" + (f"Only between us: {note}\n" if note else "")
                       + due + (f" {DISCRETION} {SAFETY}" if full else "")
                       + (f" {STOP_LINE}" if key.startswith("workout_") else "")
                       + (f" {extra}" if extra else "")
                       + (f" Be dressed and have everything put away by {self._ports.local_clock(alone_until - CLEAR_UP)}." if alone_until is not None else ""))
            actions = (ActionSpec(action_id=f"obedience:later:{row['id']}", label="Someone's around" if self._ports.only_alone(now) else "Someone's around (+2 h, once)"),)
            if self.toy is not None and uses_toy(text):            # owner, 2026-11-17: the bot runs the Deep Diver once he says it's in
                message += f" {TOY_OFFER}"
                actions = (ActionSpec(action_id=f"obedience:toy:{row['id']}", label="It's in: run it"),) + actions
        if not photos:
            actions = (ActionSpec(action_id=f"obedience:done:{row['id']}", label="Done", style="primary"),) + actions

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'assigned', lock_id = ?, task_id = ?, deadline = ?, catalog_key = ?, text = ?, mode = ? "
                              "WHERE id = ? AND status IN ('planned', 'asking')",
                              (lock_id, task_id, _iso(deadline), key, text, mode, row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_assigned", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "catalog_key": key, "mode": mode}))
                if not row.get("details") and full:
                    from reminders.service import mark_in_transaction
                    mark_in_transaction(tx, self.user_id, "obedience_safety", now)
                enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:task:{row['id']}" + (":full" if '"upgraded"' in (row.get("prepared") or "") else ""), now=now, immediate=True,
                                       text=message, actions=actions)
            return bool(done)

        if apply_transition(self._core, write=write):
            decision("obedience", "Today's obedience task was assigned in Chaster.", task=key, mode=mode, deadline=_iso(deadline))
            return True
        return False

    def _unlocked_training(self, now: datetime) -> bool:
        try:
            return bool(self.unlocked_training(now))
        except Exception:
            log_fallback(logger, "Whether training-only mode runs could not be read; it is taken as not running.")
            return False

    def _give_unlocked(self, row: dict, now: datetime) -> bool:
        """D255: today's session in a DM while he is unlocked (no lock, so no Chaster task); a screenshot of his workout app verifies it."""
        at, fits = now + PHOTO_DEADLINE, self._fits(row)
        while self._ports.today(at + PLAN_STEP).isoformat() == row["local_date"] and fits(at + PLAN_STEP):
            at += PLAN_STEP
        message = (f"Today's training (training-only mode, you're unlocked):\n{row['details']}\nWhen you're done, send me a screenshot of the "
                   f"finished workout in your app, by {self._ports.local_clock(at)}. Missing it costs nothing while you're unlocked; it just "
                   f"doesn't count. {STOP_LINE}")

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'assigned', lock_id = NULL, task_id = NULL, deadline = ? WHERE id = ? "
                              "AND status IN ('planned', 'asking')", (_iso(at), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_assigned", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "catalog_key": row["catalog_key"], "mode": None, "unlocked": True}))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:task:{row['id']}", now=now,
                                       immediate=True, text=message)
            return bool(done)

        if apply_transition(self._core, write=write):
            decision("obedience", "Today's training was given in a DM (training-only mode).", task=row["catalog_key"], deadline=_iso(at))
            return True
        return False

    def _reminder_due(self, now: datetime) -> bool:
        from reminders.service import due_in_transaction
        try:
            with self._core.transaction() as tx:
                return due_in_transaction(tx, self.user_id, "obedience_safety", now)
        except Exception:
            logger.exception("Could not read when the safety reminder was last shown; it is shown.")
            return True

    @staticmethod
    def _prepared(row: dict, mode: str) -> Task | None:
        """The version chosen at the heads-up for this answer (A0), or None (chosen now, as before)."""
        import json
        try:
            got = json.loads(row["prepared"]).get(mode) if row.get("prepared") else None
        except (ValueError, TypeError):
            return None
        return Task(got["key"], got["text"], "erotic", dm_note=got.get("note") or "") if got else None

    def _room(self, at: datetime) -> int | None:
        """D163: the minutes they are still alone at `at`; None when that isn't known (then nothing is limited)."""
        end = self._ports.alone_until(at)
        return None if end is None else int((end - at).total_seconds() // 60)

    def last_task_key(self) -> str | None:
        """Read-only (D164): the latest task that was given ("not that one again"), or None."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND task_id IS NOT NULL ORDER BY local_date DESC, slot DESC LIMIT 1", (self.user_id,))
        return None if row is None else row["catalog_key"]

    def has_task_now(self) -> bool:
        """Read-only (D163): a task is asked about or out."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND status IN ('asking', 'assigned')", (self.user_id,)) is not None

    def not_alone(self, now: datetime) -> str | None:
        """D163: they say in words that somebody is home: the task that is asked about or out comes off. None when nothing is open."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status IN ('asking', 'assigned') AND local_date = ? "
                                                  "AND details IS NULL ORDER BY slot", (self.user_id, self._ports.today(now).isoformat()))]
        said = [self._not_now(row, now) for row in rows]
        return said[0] if said else None

    def _not_now(self, row: dict, now: datetime) -> str:
        """D163: a wearer whose tasks come only while they are alone isn't. Nothing erotic is ever asked of them with somebody home, so the task
        comes off with no consequence; it is asked again later that day only while their hours alone last."""
        if row["deadline"] and now > _parse_iso(row["deadline"]) + CLOCK_SKEW:
            return "The deadline has passed, so this goes the usual way. Tell me what happened when I ask."
        if row["status"] == "assigned":
            self._take_back(row)
        moments = [m for m in self._moments(now, self._ports.task_time or self._ports.free_time) if m >= now + ASK_AGAIN]
        if not moments or row.get("slot"):
            # D228: no time alone is left today, so the day's task becomes a non-erotic one instead of none (asked about, never one already out).
            if (not row.get("slot") and row["status"] == "asking" and row["catalog_key"] == ASK_KEY
                    and (plain := self._plain_instead(row, now)) is not None):
                return plain
            if self._close(row, "skipped", "not_alone", now):
                decision("obedience", "The wearer isn't alone, so the task came off; no consequence.", task=row["catalog_key"])
            return "Then there's no task now, and it doesn't count against you."
        at = self._rng.choice(moments)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'planned', planned_at = ?, catalog_key = ?, text = '', mode = NULL, task_id = NULL, "
                              "deadline = NULL, prepared = NULL WHERE id = ? AND status IN ('asking', 'assigned')", (_iso(at), ASK_KEY, row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_moved", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "was": row["planned_at"], "planned_at": _iso(at)}))
            return bool(done)

        apply_transition(self._core, write=write)
        decision("obedience", "The wearer isn't alone now; the task is asked about again later today.", planned_at=_iso(at))
        return "Then not now, and it doesn't count against you. I'll ask again later, while you're alone."

    def _ask_card(self, row: dict, now: datetime) -> tuple[str, tuple]:
        """Owner, 2026-11-15: before the task, "Are you alone right now?". Alone = the full version, not alone = a discreet one; both mandatory."""
        if row.get("slot") in DOOR_SLOTS:
            return DOOR_ASK.format(task=row["text"] if self.photos() else without_photo(row["text"])), (
                ActionSpec(action_id=f"obedience:door:{row['id']}", label="I'll do it"), ActionSpec(action_id=f"obedience:skip:{row['id']}", label="Skip"))
        text = (f"Your task for today is ready. Are you alone right now? Alone gets the full version, not alone a discreet one; both are "
                f"mandatory. Answer when you can, even in quiet hours; unanswered at midnight counts as a missed task.")
        actions = (ActionSpec(action_id=f"obedience:alone:{row['id']}", label="I'm alone"),
                   ActionSpec(action_id=f"obedience:discreet:{row['id']}", label="Not alone"))
        if self._ports.only_alone(now):
            text = ("Your task for today is ready. Are you alone right now? It's only for when you are; if you aren't, I'll ask another time. "
                    "Unanswered at midnight counts as a missed task.")
        elif self.custom is None and row.get("slot") != OPTIONAL_SLOT:
            # D231: alone but short of time: something to wear while doing other things.
            text = ("Your task for today is ready. Are you alone right now? Alone gets the full version; alone but short of time, something you "
                    "wear while you do other things; not alone, a discreet one. All are mandatory. Answer when you can, even in quiet hours; "
                    "unanswered at midnight counts as a missed task.")
            actions = actions[:1] + (ActionSpec(action_id=f"obedience:busy:{row['id']}", label="Alone, but busy"),) + actions[1:]
        if row.get("slot") == OPTIONAL_SLOT and not self._ratchet_extra():
            text, actions = OPTIONAL_ASK, actions + (ActionSpec(action_id=f"obedience:skip:{row['id']}", label="Skip"),)
        return text, actions

    def _ask(self, row: dict, now: datetime) -> None:
        text, actions = self._ask_card(row, now)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'asking', asked_at = ? WHERE id = ? AND status = 'planned'",
                              (_iso(now), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.alone_asked", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"]}))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:ask:{row['id']}" + (f":{row['planned_at']}" if row.get("asked_at") else ""), now=now, immediate=True,
                                       text=text, actions=actions)
            return bool(done)

        if apply_transition(self._core, write=write):
            decision("obedience", "The wearer was asked whether he is alone before today's task.", day=row["local_date"])

    def _answer(self, row: dict, mode: str, now: datetime) -> str:
        if mode == ALONE and row["status"] == "assigned" and row.get("mode") == DISCREET and not row.get("details"):
            return self._upgrade(row, now)
        if str(row.get("catalog_key") or "").startswith("training:"):
            return "That question was withdrawn: today's task is your workout."     # D130: Claude's `training-today` replaced it
        if row["status"] != "asking" or row.get("mode"):
            return "Already answered."
        if mode == DISCREET and self._ports.only_alone(now) and row.get("slot") not in DOOR_SLOTS:
            return self._not_now(row, now)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET mode = ? WHERE id = ? AND status = 'asking' AND mode IS NULL", (mode, row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.alone_answered", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "mode": mode}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "Already answered."
        decision("obedience", "The wearer answered the alone question.", mode=mode)
        started = False
        try:
            started = self._start(self._row(row["id"]), now)
        except Exception:
            logger.exception("The obedience task could not start after the answer; it is retried.")
        if not started and (self._row(row["id"]) or {}).get("status") == "skipped":
            return "Noted."                                              # the reason is in its own message
        if self._ports.only_alone(now):
            return "It's in Chaster now." if started else "It comes as soon as Chaster's task slot is free."
        head = {ALONE: "Alone: the full version.", BUSY: "Alone but busy: something you wear while you do other things."}.get(mode, "Not alone: a discreet version.")
        return f"{head} It's in Chaster now." if started else f"{head} It comes as soon as Chaster's task slot is free."

    def _plain_instead(self, row: dict, now: datetime) -> str | None:
        """D228: not alone and no time alone left today, so today's task becomes a non-erotic one (NOT_ALONE_TASKS), given now and counted as usual. Not yesterday's. None
        when it could not be set (the row changed meanwhile): the old way then applies."""
        day = self._ports.today(now)
        with self._core.transaction() as tx:
            last = {r["catalog_key"] for r in tx.fetch_all("SELECT catalog_key FROM obedience_tasks WHERE user_id = ? AND local_date = ?",
                                                             (self.user_id, (day - timedelta(days=1)).isoformat()))}
        task = self._rng.choice([t for t in NOT_ALONE_TASKS if t.key not in last] or list(NOT_ALONE_TASKS))

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET catalog_key = ?, text = ?, mode = ?, status = 'planned', planned_at = ?, anytime = 1 "
                              "WHERE id = ? AND status = 'asking' AND mode IS NULL", (task.key, task.text, DISCREET, _iso(now), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.alone_answered", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "mode": DISCREET, "plain": task.key}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return None
        decision("obedience", "The wearer isn't alone: today's task is a non-erotic one instead.", task=task.key)
        started = False
        try:
            started = self._start(self._row(row["id"]), now)
        except Exception:
            logger.exception("The non-erotic task could not start after the answer; it is retried.")
        head = "Then something that isn't erotic: today's task is a short workout."
        return f"{head} It's in Chaster now." if started else f"{head} It comes as soon as Chaster's task slot is free."

    def _upgrade(self, row: dict, now: datetime) -> str:
        """Owner, 2026-11-16 22:40: the discreet version went out because the alone question went unanswered for 15 minutes; a late "I'm alone"
        swaps it for the full version while no photo has been sent. The discreet task is taken back in Chaster and the full one goes out with
        its own fresh deadline. Never the other way round (alone -> discreet stays as answered)."""
        if self._ports.halted():
            return "Already answered."
        try:
            current = self._chaster.current_task(row["lock_id"]) if row["task_id"] else None
            if current is None or current.get("id") != row["task_id"]:
                return "Already answered."                              # a photo is in, or Chaster no longer shows it: nothing to swap
            self._chaster.unassign(row["lock_id"])
        except Exception:
            logger.exception("The discreet task could not be taken back in Chaster; no swap.")
            return "I couldn't swap it right now. Do the discreet version."

        import json
        try:
            marked = json.dumps({**json.loads(row["prepared"]), "upgraded": True}) if row.get("prepared") else json.dumps({"upgraded": True})
        except (ValueError, TypeError):
            marked = json.dumps({"upgraded": True})

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'asking', mode = ?, catalog_key = ?, task_id = NULL, deadline = NULL, prepared = ? "
                              "WHERE id = ? AND status = 'assigned' AND mode = ?", (ALONE, ASK_KEY, marked, row["id"], DISCREET)).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.alone_answered", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "mode": ALONE, "late": True}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "Already answered."
        decision("obedience", "A late 'I'm alone' swapped the discreet task for the full version.", task=row["catalog_key"])
        started = False
        try:
            started = self._start(self._row(row["id"]), now)
        except Exception:
            logger.exception("The full version could not start after the swap; it is retried.")
        return ("Alone: the full version instead. It's in Chaster now." if started
                else "Alone: the full version instead. It comes as soon as Chaster's task slot is free.")

    def swap_to_busy_by_claude(self, row_id: str, *, reason: str, now: datetime) -> str | None:
        """D233 (owner, 2026-12-17: "I didn't have the alone but busy option before that"): Claude swaps a full-version task that is out,
        with no photo yet, for one he wears while doing other things, as `_upgrade` swaps the other way. Never a training session. None when
        refused, else what he is told."""
        row = self._row(row_id)
        if (row is None or row["status"] != "assigned" or row.get("mode") != ALONE or row.get("details") or not row.get("task_id")
                or self._ports.halted() or self._pick_background(self._ports.today(now)) is None):
            return None
        try:
            current = self._chaster.current_task(row["lock_id"])
            if current is None or current.get("id") != row["task_id"]:
                return None                                             # a photo is in, or Chaster no longer shows it
            self._chaster.unassign(row["lock_id"])
        except Exception:
            logger.exception("The task could not be taken back in Chaster; no swap.")
            return None

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = 'asking', mode = ?, catalog_key = ?, task_id = NULL, deadline = NULL, prepared = NULL "
                              "WHERE id = ? AND status = 'assigned' AND mode = ?", (BUSY, ASK_KEY, row_id, ALONE)).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.alone_answered", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row_id, "mode": BUSY, "by": "claude"}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return None
        decision("obedience", "Claude swapped a full-version task for one to wear while busy.", task=row["catalog_key"], reason=reason)
        started = False
        try:
            started = self._start(self._row(row_id), now)
        except Exception:
            logger.exception("The wear task could not start after the swap; it is retried.")
        return "swapped; in Chaster now" if started else "swapped; it goes to Chaster when its slot is free"

    # ------------------------------------------------------------------ gear list (owner, 2026-11-15)

    def owned_gear(self) -> frozenset:
        """His gear: DEFAULT_OWNED, changed by his own `gear add` / `gear remove`."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT gear, owned FROM obedience_gear WHERE user_id = ?", (self.user_id,))
        owned = set(self.default_owned)
        for r in rows:
            (owned.add if r["owned"] else owned.discard)(r["gear"])
        return frozenset(owned & ALL_GEAR)

    # Owner, 2026-11-16: "gear remove shouldn't work instantly". `remove_wait(user_id, piece, now)` returns the reply when the removal
    # waits (opt_outs, while locked) or None to apply it at once; `add_hook(user_id, piece, now)` withdraws a waiting removal.
    remove_wait: Callable[[str, str, datetime], str | None] | None = None
    add_hook: Callable[[str, str, datetime], object] | None = None
    _AT_ONCE = ("broken", "broke", "lost", "never_had", "never_owned", "dont_have", "don't_have", "not_mine")

    def task_now(self, now: datetime) -> str:
        """`task now` (owner, 2026-11-25): today's task comes now instead of at its random moment. The heads-up (a plug day) goes out at once
        and the task follows on the next pass, a minute or two later."""
        if self._ports.in_exemption() or self._ports.paused(now):
            return "Not now: tasks are paused (an exemption, a health break or a vacation)."
        if not (self._ports.free_time(now) and self._ports.free_time(now + PHOTO_DEADLINE)):
            return "Only in your free time, with the photo hour still inside it."
        day = self._ports.today(now)
        self._plan(now)
        row = self._row_for(day)
        if row is None:
            return "There's no task for you today."
        if row["status"] != "planned" or _parse_iso(row["planned_at"]) <= now:
            if row["status"] == "assigned" and (named := task_name(row)) is not None:     # D191 (live, 2026-12-11: they didn't know the workout was it)
                due = f", due by {self._ports.local_clock(_parse_iso(row['deadline']))}" if row.get("deadline") else ""
                return f"Today's task is already out: {named}{due}."
            return "Today's task is already out." if row["status"] in ("planned", "asking", "assigned") else "You've had today's task."
        soon = now + timedelta(seconds=1)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET planned_at = ? WHERE id = ? AND status = 'planned'", (_iso(soon), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_brought_forward", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "was": row["planned_at"]}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "Today's task is already out."
        decision("obedience", "Today's task was brought forward at his request (`task now`).")
        try:
            self._prep_notice(now)
        except Exception:
            logger.exception("The heads-up could not be prepared; the task still comes.")
        return "Today's task is coming now: give me a minute or two."

    def extra_task_command(self, user_id: str, text: str, now: datetime) -> str | None:
        """`extra task` or `extra task at 21:00` (owner, 2026-11-16: "I don't have a workout today, so I feel it's only right I have a proper
        erotic task"): ONE extra erotic task today (slot 1), run like any other (alone question, Chaster, photo, vote, the usual
        consequences). Only in free time, with the photo hour still inside it; never during an exemption, a pause or with erotic tasks off.
        None when the message is not this request."""
        said = " ".join((text or "").lower().split()).strip(" .!?")
        if user_id == self.user_id and _TASK_NOW.fullmatch(said):
            return self.task_now(now)
        match = _EXTRA_TASK.fullmatch(said)
        if user_id != self.user_id or match is None:
            return None
        if self.training_first(now):
            return "First things first: today's workout (or task) isn't in yet. Ask me again when it is."
        if not self._ports.feature_on("erotic_tasks"):
            return "Erotic tasks are switched off for you."
        if self._ports.in_exemption() or self._ports.paused(now):
            return "Not now: tasks are paused (an exemption, a health break or a vacation)."
        started = self._ports.window_started()
        if started is not None and now - started < EXTRA_WINDOW_WAIT:
            return f"Not in a Penalty Window's first day. Ask again after {self._ports.local_clock(started + EXTRA_WINDOW_WAIT)}."
        day = self._ports.today(now)
        at = now + timedelta(minutes=5)
        if match.group("at"):
            wanted = match.group("at").zfill(5)
            probe = now
            while self._ports.today(probe) == day and self._ports.local_clock(probe) != wanted:
                probe += timedelta(minutes=1)
            if self._ports.today(probe) != day:
                return f"{wanted} has already passed today."
            at = max(at, probe)
        if not (self._ports.free_time(at) and self._ports.free_time(at + PHOTO_DEADLINE)):
            return "That's outside your free time (the photo hour has to fit in it too). Pick an earlier time."
        if plan_extra_task(self._core, self.user_id, day, at, now) is None:
            return "You've already had your extra task today. One a day."
        return (f"Good. An extra task at {self._ports.local_clock(at)}: I'll ask whether you're alone, then it goes to Chaster. "
                + ("It counts like any task: a photo, the vote, and the usual consequences if it isn't done. Verified, it earns" if self.photos() else
                   "It counts like any task, with the usual consequences if it isn't done. Done, it earns") + f" +{EXTRA_REWARD} "
                "toward your next token.")

    def toy_command(self, user_id: str, text: str, now: datetime):
        """`run toy [minutes]`: the bot runs the Deep Diver for his assigned Deep Diver task. None when the message is not this request."""
        said = " ".join((text or "").lower().split()).strip(" .!?")
        match = _RUN_TOY.fullmatch(said)
        if user_id != self.user_id or match is None:
            return None
        if self.toy is None:
            return "I can't run the toy for you."
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status = 'assigned' "
                                                  "ORDER BY created_at DESC", (self.user_id,))]
        row = next((r for r in rows if uses_toy(r["text"] or "")), None)
        if row is None:
            return "There's no Deep Diver task to run right now."
        minutes = int(match.group("min")) if match.group("min") else None
        if minutes is not None and minutes < 1:
            return "Give me at least one minute."
        return self._run_toy(row, now, minutes=minutes)

    def gear_command(self, user_id: str, text: str, now: datetime) -> str | None:
        """`gear`, `gear add <piece>`, `gear remove <piece>` (`... broken` / `lost` / `never had`: at once); None for any other message."""
        text = (text or "").strip().rstrip(" .,;!")
        words = text.lower().split()
        if not words or words[0] != "gear" or user_id != self.user_id:
            return None
        # Live, 2026-12-10 (D165): "Gear add clothespins.  Gear add clamps" in one message was "I don't know that piece".
        each = [part for part in re.split(r"(?=\bgear\s+(?:add|remove)\b)", text, flags=re.IGNORECASE) if part.strip(" .,;!")]
        if len(each) > 1:
            return "\n".join(said for part in each if (said := self.gear_command(user_id, part, now)) is not None)
        if len(words) == 1:
            return self._gear_list()
        if words[1] not in ("add", "remove") or len(words) < 3:
            return "Use `gear`, `gear add <piece>` or `gear remove <piece>`."
        rest, label = words[2:], None
        if words[1] == "add" and "as" in rest[1:]:
            cut = rest.index("as", 1)
            label = " ".join(text.strip().split()[2 + cut + 1:]).strip()[:60] or None     # their own words, case kept
            rest = rest[:cut]
        name = "_".join(rest).replace("-", "_").replace("&", "and").replace("\u2019", "'")
        reason = next((r for r in self._AT_ONCE if name.endswith("_" + r)), None) if words[1] == "remove" else None
        if reason is not None:
            name = name[: -len(reason) - 1]
        gear = name if name in GEAR else GEAR_ALIASES.get(name)
        several = [part for part in re.split(r"\s*(?:[,;.+&\n]|\band\b)\s*", " ".join(rest)) if part] if gear is None and label is None else []
        if len(several) > 1:
            return "\n".join(self.gear_command(user_id, f"gear {words[1]} {re.sub(r'^(?:an?|the|my|some) ', '', part)}", now) for part in several)
        if gear is None:
            return f"I don't know that piece. Pieces: {', '.join(sorted(ROLE.values() if self.generic_names else set(GEAR) - GYM))}."
        owned = 1 if words[1] == "add" else 0
        if owned and self.add_hook is not None:
            try:
                self.add_hook(user_id, gear, now)
            except Exception:
                logger.exception("A waiting gear removal could not be withdrawn; the piece is added anyway.")
        if not owned and reason is None and gear in self.owned_gear() and self.remove_wait is not None:
            try:
                waiting = self.remove_wait(user_id, gear, now)
            except Exception:
                logger.exception("Could not read whether the removal waits; it waits (never a loophole by accident).")
                waiting = "That can't be changed right now. Try again later."
            if waiting is not None:
                return waiting
        return self.set_gear(gear, owned, now, reason=reason, label=label)

    def set_gear(self, gear: str, owned: int, now: datetime, *, reason: str | None = None, label: str | None = None) -> str:
        """The change itself (also opt_outs' "Yes, remove it")."""

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO obedience_gear (user_id, gear, owned, changed_at, label) VALUES (?, ?, ?, ?, ?) "
                       "ON CONFLICT (user_id, gear) DO UPDATE SET owned = excluded.owned, changed_at = excluded.changed_at, "
                       "label = COALESCE(excluded.label, label)", (self.user_id, gear, owned, _iso(now), label))
            write_event(tx, DomainEvent(event_type="obedience.gear_changed", source_module="obedience", occurred_at=now,
                                        payload={"user_id": self.user_id, "gear": gear, "owned": bool(owned), "reason": reason}))

        apply_transition(self._core, write=write)
        decision("obedience", "The wearer changed his gear list.", gear=gear, owned=bool(owned), reason=reason)
        name = label or self._gear_name(gear, self.labels())
        if owned:
            return f"Added: {name}. Tasks that need it can come now."
        return f"Removed: {name}. Tasks that need it wait until you add it back."

    def _gear_list(self) -> str:
        owned, labels = self.owned_gear(), self.labels()
        have = ", ".join(self._gear_name(g, labels) for g in GEAR if g in owned) or "nothing"
        missing = ", ".join(self._gear_name(g) for g in GEAR if g not in owned and (self.generic_names or g not in GYM)) or "nothing"
        how = "Just tell me when you get something new or a piece breaks, and I ask whether to change the list."          # D165
        if self.generic_names:
            how += " `gear add <piece> as <your name for it>` gives a piece your own name."
        return f"Your gear: {have}.\nTasks waiting for: {missing}.\n{how}"

    # ------------------------------------------------------------------ poll

    def poll(self, now: datetime) -> int:
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM obedience_tasks WHERE user_id = ? AND status IN ('assigned', 'submitted')",
                                                  (self.user_id,))]
        decided = 0
        for row in rows:
            try:
                decided += self._poll_one(row, now)
            except Exception:
                logger.exception("Polling an obedience task failed; it is retried.")
        return decided

    def _poll_one(self, row: dict, now: datetime) -> int:
        deadline = _parse_iso(row["deadline"])
        if row.get("lock_id") is None and row.get("task_id") is None and str(row["catalog_key"]).startswith("training:"):
            # D255: given in a DM in training-only mode; only a screenshot decides it. Past its deadline it comes off with no consequence.
            if now <= deadline + CLOCK_SKEW:
                return 0
            return int(self._close(row, "skipped", "missed_unlocked", now,
                                   text="No screenshot came for today's workout. While you're unlocked that costs nothing; it just doesn't count."))
        entry = self._chaster.task_entry(row["lock_id"], row["task_id"])
        if entry is None or entry.get("status") == "removed":
            if now <= deadline + CLOCK_SKEW:
                if not self.photos():
                    self._drop_photo(row)
                return 0
            try:
                current = self._chaster.current_task(row["lock_id"])
                if current is not None and current.get("id") == row["task_id"] and not self._ports.halted():
                    self._chaster.unassign(row["lock_id"])
            except Exception:
                logger.exception("A missed obedience task could not be taken back; it is still decided.")
            return self._fail(row, "missed", now)
        submitted = _parse_iso(entry["createdAt"]) if isinstance(entry.get("createdAt"), str) else None
        if submitted is not None and submitted > deadline + CLOCK_SKEW:
            return self._fail(row, "late", now)
        if entry.get("status") == "abandoned":                          # given up in Chaster: before D162 it waited for a vote that never came, then passed
            return self._fail(row, "abandoned", now)
        if not self.photos():                                           # also a photo he sent while one was still asked for: no vote decides about him
            return self._believed(row, now, submitted)[0]
        review = entry.get("peerVerification") if isinstance(entry.get("peerVerification"), dict) else {}
        status = review.get("status")
        if row["status"] == "assigned" or row["review_status"] != status:
            self._update(row["id"], status="submitted", submitted_at=_iso(submitted) if submitted else None, review_status=status)
        exam = program_reward(row["catalog_key"])
        if exam is not None and (status == "verified" or submitted is not None and now > submitted + VOTE_LIMIT and status != "rejected"):
            self._close(row, "passed", "verified" if status == "verified" else "unknown", now, surprise=exam, text=EXAM_PASSED.format(reward=exam))
            return 1
        if status == "verified":
            # Training and board tasks pay their own rewards, so they never draw a surprise.
            own = not row["catalog_key"].startswith(("training:", "board:", "kneel:"))
            if own and row.get("slot") == 1:              # the extra task he asked for (owner, 2026-12-02): a fixed reward
                if self._close(row, "passed", "verified", now, text=f"Your extra task was verified. Good: +{EXTRA_REWARD} toward your next token.",
                               surprise=EXTRA_REWARD):
                    decision("obedience", "Extra task reward.", task=row["catalog_key"], reward=EXTRA_REWARD)
                return 1
            surprise = own and self._rng.random() < SURPRISE_SHARE
            text = ("Your task was verified. Good. And a surprise: +" + SURPRISE_REWARD + " toward your next token."
                    if surprise else "Your task was verified. Good.")
            if row["catalog_key"].startswith("board:"):
                text = None                         # live, 2026-12-07: the board says it itself ("Board task verified: +0.20 ..."), once

            if self._close(row, "passed", "verified", now, text=text, surprise=SURPRISE_REWARD if surprise else None) and surprise:
                decision("obedience", "Surprise reward for a verified task.", task=row["catalog_key"])
            return 1
        if status == "rejected":
            return self._fail(row, "rejected", now)
        if submitted is not None and now > submitted + VOTE_LIMIT:
            self._close(row, "passed", "unknown", now)                  # a vote that never ends never counts against him
            return 1
        return 0

    def _drop_photo(self, row: dict) -> None:
        """D162: the photos were switched off while this task was out: the same task goes in again without one, same deadline."""
        current = self._chaster.current_task(row["lock_id"])
        if current is None or current.get("id") != row["task_id"] or current.get("verificationRequired") is not True or self._ports.halted():
            return
        text = without_photo(row["text"] or "")
        self._chaster.unassign(row["lock_id"])
        task_id = self._chaster.assign(row["lock_id"], chaster_brief(text)[:200], photo=False)
        self._update(row["id"], task_id=task_id, text=text)
        decision("obedience", "The task that is out needs no photo any more.", task=row["catalog_key"])

    def _believed(self, row: dict, now: datetime, at: datetime | None = None, *, tell: bool = True) -> tuple[int, str]:
        """D162: a task done on his word (no photo, no vote): it counts like a verified one, except toward Honesty, which needs proof.
        Returns (1 when it was decided now, what he is told)."""
        own = not row["catalog_key"].startswith(("training:", "board:", "kneel:"))
        surprise, text = None, "Good. Your task counts as done."
        if row["catalog_key"].startswith("training:") and (named := task_name(row)) is not None:      # D191: which one, and what they managed
            text = (f"Good. {named[0].upper()}{named[1:]} counts as done. How did it go? Tell me what you managed, the way you'd say it "
                    "(\"Goblet squat 20 lb 12, 12, 10\"), and I keep track.")
        if own and row.get("slot") == 1:
            surprise, text = EXTRA_REWARD, f"Good. Your extra task counts as done: +{EXTRA_REWARD} toward your next token."
        elif (exam := program_reward(row["catalog_key"])) is not None:
            surprise, text = exam, EXAM_PASSED.format(reward=exam)
        elif own and self._rng.random() < SURPRISE_SHARE:
            surprise, text = SURPRISE_REWARD, f"Good. Your task counts as done. And a surprise: +{SURPRISE_REWARD} toward your next token."
        self._update(row["id"], submitted_at=_iso(at or now), review_status=HIS_WORD)
        board = row["catalog_key"].startswith("board:")                 # the board says it itself, once
        if not self._close(row, "passed", "verified", now, text=text if tell and not board else None, surprise=surprise, his_word=True):
            return 0, "That task is already decided."
        decision("obedience", "A task counts as done on the wearer's word; no photo is asked of them.", task=row["catalog_key"], surprise=surprise)
        return 1, text

    # ------------------------------------------------------------------ a screenshot of his workout app (D199)

    def training_dates(self, dates: list[str]) -> list[str]:
        """Read-only: which of these local dates have a training session."""
        with self._core.transaction() as tx:
            return [d for d in dates if tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND catalog_key LIKE 'training:%'",
                                                     (self.user_id, d)) is not None]

    def screenshot_proof(self, local_date: str, now: datetime) -> tuple[str, str]:
        """D199 (owner, 2026-12-13: he asked to "send a screenshot of the workout in the app I use"): that day's training session, shown done in his
        workout app. Not decided yet (out in Chaster before its deadline,
        or not given yet): it passes like a verified photo. Taken off that day by an exemption, plans or no free time: credited (CLAUDE_CREDITABLE).
        Anything already decided stays as it is, as a photo after the deadline would. Returns (state, what he is told); state: passed | credited | already |
        decided | none."""
        with self._core.transaction() as tx:
            found = tx.fetch_one("SELECT * FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND catalog_key LIKE 'training:%' "
                                 "ORDER BY created_at DESC LIMIT 1", (self.user_id, local_date))
        if found is None:
            return "none", "There's no training session of mine on that day, so it doesn't count toward anything. Well done all the same."
        row = dict(found)
        named = task_name(row) or "your workout"
        named = named[0].upper() + named[1:]
        if row["status"] == "passed":
            return "already", f"{named} already counts."
        late = row["status"] == "assigned" and row["deadline"] and now > _parse_iso(row["deadline"]) + CLOCK_SKEW
        if row["status"] in ("planned", "asking", "assigned", "submitted") and not late:
            self._update(row["id"], submitted_at=_iso(now), review_status=SCREENSHOT)
            if not self._close(row, "passed", "verified", now):
                return "already", "That session is already decided."
            self._take_back(row)
            decision("obedience", "A training session counts as verified by a screenshot of his workout app.", task=row["catalog_key"], day=local_date)
            return "passed", f"{named} counts as verified."
        if (row["status"], row["outcome"]) in CLAUDE_CREDITABLE and credit_training(
                self._core, self.user_id, local_date, now, creditable=CLAUDE_CREDITABLE, by=SCREENSHOT, reason="a screenshot of his workout app"):
            return "credited", f"{named} counts as verified after all."
        if late:
            return "decided", f"{named} is past its deadline, so the screenshot comes too late for it, as a photo would."
        return "decided", f"{named} was already decided ({row['outcome'] or row['status']}), so a screenshot doesn't change it."

    def open_task(self) -> dict | None:
        """The task that is out in Chaster now (D162: "done" in the chat means this one), or None."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM obedience_tasks WHERE user_id = ? AND status = 'assigned' ORDER BY slot LIMIT 1", (self.user_id,))
        return None if row is None else dict(row)

    def _done(self, row: dict, now: datetime) -> str:
        """D162: "Done" on the card or in words, for a wearer whose tasks need no photo."""
        if self.photos():
            return "I need the photo in Chaster for that."
        if row["status"] != "assigned":
            return "That task isn't out yet."
        if row["deadline"] and now > _parse_iso(row["deadline"]) + CLOCK_SKEW:
            return "The deadline has passed, so this goes the usual way. Tell me what happened when I ask."
        decided, said = self._believed(row, now, tell=False)
        if decided:
            self._take_back(row)
        return said

    def _fail(self, row: dict, reason: str, now: datetime) -> int:
        if row["catalog_key"].startswith(PROGRAM):                       # D299: a missed check-in (protocol/), never an incident
            again = row["catalog_key"].startswith("kneel:exam:")
            if not self._own_fault(row, reason, now):
                self._close(row, "failed", reason, now, text="Not passed this time. You try the exam again in two weeks." if again else None)
            return 1
        if row["catalog_key"].startswith("training:short:"):             # Q4c: the short session is optional, missing it costs nothing
            if self._close(row, "skipped", reason, now):
                decision("obedience", "The optional short training session was skipped; no consequence.", task=row["catalog_key"])
            return 1
        if self._own_fault(row, reason, now):
            return 1
        if self._close(row, "failed", reason, now):
            self._ports.raise_failure(row, reason, now)
            decision("obedience", "An obedience task failed; the wearer is asked to explain.", task=row["catalog_key"], reason=reason)
        return 1

    def _own_fault(self, row: dict, outcome: str, now: datetime) -> bool:
        """D285: a miss the bot caused itself is no miss: the task comes off, and they are told only that."""
        if self.own_fault(row, outcome, now) is None:
            return False
        when = "Today's" if self._ports.today(now).isoformat() == row["local_date"] else "Yesterday's"
        return self._close(row, "cancelled", "own_fault", now, text=f"{when} task is off, and it doesn't count against you.")

    # ------------------------------------------------------------------ the wearer's button

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        row = self._row(row_id)
        if row is None or row["user_id"] != user_id:
            return "That isn't yours to decide."
        if action == "toystop":
            stopped = self.toy is not None and self.toy.stop()
            moved = self._toy_unpause(row, now)                 # a pause that ends with Stop still moves the deadline
            return (TOY_STOPPED + moved) if stopped else "Nothing is running."
        if action == "toypause":
            if self.toy is None or not self.toy.pause():
                return "Nothing is running."
            self._toy_paused[row["id"]] = now
            decision("obedience", "The wearer paused the toy.", task=row["catalog_key"])
            return OutgoingMessage(text=TOY_PAUSED, actions=self._toy_buttons(row["id"], paused=True))
        if action == "toygo":
            if self.toy is None or not self.toy.resume():
                return "Nothing is paused."
            moved = self._toy_unpause(row, now)
            decision("obedience", "The wearer continued the toy.", task=row["catalog_key"])
            return OutgoingMessage(text="Running again." + moved, actions=self._toy_buttons(row["id"]))
        if action in ("toyweak", "toyright", "toymuch"):
            return self._toy_feedback(row, action, now)
        again = re.fullmatch(r"toy(\d{1,3})", action)
        if again is not None:                                    # "Try again (N min)": what was left of a session that broke off
            if row["status"] != "assigned":
                return "That task is already decided."
            return self._run_toy(row, now, minutes=max(1, int(again.group(1))))
        if action not in ("cannot", "later", "alone", "discreet", "busy", "toy", "plans", "move", "skip", "done", "door"):
            return "That isn't one of the options."
        if row["status"] not in ("planned", "asking", "assigned", "submitted"):
            return "That task is already decided."
        if action == "skip":
            return self._skip_optional(row, now)
        if action == "done":
            return self._done(row, now)
        if action == "plans":
            return self._plans(row, now)
        if action == "move":                                     # D174: no time today, which is no party
            return self._plans(row, now).replace("Enjoy it. ", "Good that you said so. ", 1)
        if action == "toy":
            return self._run_toy(row, now)
        if action == "later":
            return self._postpone(row, now)
        if row.get("slot") in DOOR_SLOTS and action in ("alone", "discreet", "busy") or action == "door":
            if row.get("slot") not in DOOR_SLOTS:
                return "That isn't one of the options."
            return self._not_now(row, now) if action == "discreet" else self._answer(row, DISCREET, now)
        if action in ("alone", "discreet", "busy"):
            return self._answer(row, {"alone": ALONE, "discreet": DISCREET, "busy": BUSY}[action], now)
        # Brat gaps, 2026-11-30: not on a photo already in review (watching the vote go badly) and not after the deadline; a health need
        # then is said when he is asked about it, where it always clears.
        if row["status"] == "submitted":
            return "Your photo is already in review, so this one stays. If something happened, you can say so if I ask about it."
        if row["deadline"] and now > _parse_iso(row["deadline"]):
            return "The deadline has passed, so this goes the usual way. If it was a health or safety need, say so when I ask, and it never counts."
        self._take_back(row)
        self._close(row, "cancelled", "health_or_safety", now)
        decision("obedience", "An obedience task was cancelled for health or safety; no consequence.", task=row["catalog_key"])
        return "Cancelled, no consequence. Look after yourself first."

    def _plans(self, row: dict, now: datetime) -> str:
        """Owner, 2026-11-29: "I have plans". Before the deadline only (after it, the normal explanation applies); a photo already sent
        stays in review. The Chaster task is taken back, the task closes as cancelled / plans."""
        if row["status"] == "submitted":
            return "Your photo is already in, so this one stays. Enjoy your plans."
        if row["deadline"] and now > _parse_iso(row["deadline"]):
            return "The deadline has passed, so this goes the usual way. Tell me what happened when I ask."
        self._take_back(row)
        if not self._close(row, "cancelled", "plans", now):
            return "That task is already decided."
        decision("obedience", "A task came off for the wearer's plans; no consequence.", task=row["catalog_key"])
        if row["catalog_key"].startswith(PROGRAM):                       # D299: free, and no paused day
            return "Enjoy your plans. This moves to another day, free."
        full_training = row["catalog_key"].startswith("training:") and not row["catalog_key"].startswith("training:short:")
        if full_training:
            return self._honest_day(f"{PLANS_DONE_TRAINING} {moved_line(self._landing(row))}", now)
        if row["catalog_key"] in (ASK_KEY, "") or row["catalog_key"].startswith(("workout_", "board:")):
            return self._honest_day(PLANS_DONE, now)
        return self._honest_day(f"{PLANS_DONE} {moved_line(None, erotic=True)}", now)

    def _skip_optional(self, row: dict, now: datetime) -> str:
        """D137: Skip on the optional task, only before he took it (answered whether he is alone)."""
        if row.get("slot") not in (OPTIONAL_SLOT, *DOOR_SLOTS):
            return "That isn't one of the options."
        if row.get("slot") == OPTIONAL_SLOT and self._ratchet_extra():
            return "The ratchet made this task mandatory: it counts like any task now."
        if row.get("mode") is not None or row["status"] not in ("planned", "asking"):
            return "You took this one, so it counts like any task now."
        if not self._close(row, "skipped", "optional_declined", now):
            return "That task is already decided."
        decision("obedience", "The optional task was skipped; no consequence.", day=row["local_date"])
        return "Skipped. No consequence."

    def _landing(self, row: dict) -> date | None:
        """Owner, 2026-12-06: the day an excused full session of `row` is expected back (its original day when `row` is itself a make-up)."""
        plan = getattr(self, "training", None)
        if plan is None or not hasattr(plan, "next_makeup_day"):
            return None
        try:
            day = date.fromisoformat(row["local_date"])
            origin = plan.makeup_origin(day) or row["local_date"]
            return plan.next_makeup_day(origin, day)
        except Exception:
            logger.exception("The make-up day could not be forecast; the reply leaves it out.")
            return None

    def _tell_moved(self, row: dict, why: str, now: datetime) -> None:
        """A full training session that came off without his doing (an exemption, no free time): one DM naming the day it lands on."""
        key = row.get("catalog_key") or ""
        if not key.startswith("training:") or key.startswith("training:short:"):
            return
        text = f"Today's workout couldn't happen ({why}): no consequence. {moved_line(self._landing(row))}"
        apply_transition(self._core, write=lambda tx, _s: enqueue_in_transaction(
            tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:moved:{row['id']}", text=text, now=now))

    def _remind_moved(self, now: datetime) -> None:
        """Owner, 2026-12-06: a make-up session still open MOVED_REMIND_BEFORE its deadline gets one reminder that missing it costs the day."""
        plan = getattr(self, "training", None)
        if plan is None or not hasattr(plan, "makeup_origin"):
            return
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT id, local_date, deadline, planned_at FROM obedience_tasks WHERE user_id = ? AND status = 'assigned' "
                                                  "AND catalog_key LIKE 'training:%' AND catalog_key NOT LIKE 'training:short:%' AND deadline IS NOT NULL",
                                                  (self.user_id,))]
        for row in rows:
            deadline = _parse_iso(row["deadline"])
            if now >= deadline or now < deadline - MOVED_REMIND_BEFORE or now < _parse_iso(row["planned_at"]) + MOVED_REMIND_AFTER_START:
                continue
            origin = plan.makeup_origin(date.fromisoformat(row["local_date"]))
            if origin is None:
                continue
            text = (f"Reminder: today's workout is the one moved from {_day_name(date.fromisoformat(origin))}, due by "
                    f"{self._ports.local_clock(deadline)}. Missing it counts as a missed task, and an unexplained one makes today not clean. "
                    "If plans come up, tell me and it moves again.")
            apply_transition(self._core, write=lambda tx, _s, r=row, t=text: enqueue_in_transaction(
                tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:moved_remind:{r['id']}", text=t, now=now, immediate=True))

    def done_in_time(self, task_prefix: str, said_at: datetime, now: datetime) -> str | None:
        """D203 (live, 2026-12-14): the wearer said a task was done in a message sent before its deadline (read late, the bot was off), was asked
        "is it done?", and the task failed as missed before they answered yes. Their yes counts as of when they said it: the task passes on their
        word and its open finding closes. None when there is no such task (another one, or one they told about after its deadline)."""
        if not task_prefix or self.photos():
            return None

        def write(tx: Transaction, _s: object) -> dict | None:
            row = tx.fetch_one("SELECT * FROM obedience_tasks WHERE user_id = ? AND id LIKE ? AND status = 'failed' AND outcome = 'missed'",
                               (self.user_id, task_prefix + "%"))
            if row is None or not row["deadline"] or said_at > _parse_iso(row["deadline"]) + CLOCK_SKEW:
                return None
            tx.execute("UPDATE obedience_tasks SET status = 'passed', outcome = 'verified', review_status = 'his_word', submitted_at = ?, decided_at = ? "
                       "WHERE id = ? AND status = 'failed'", (_iso(said_at), _iso(now), row["id"]))
            write_event(tx, DomainEvent(event_type="obedience.done_in_time", source_module="obedience", occurred_at=now,
                                        payload={"obedience_task_id": row["id"], "said_at": _iso(said_at)}))
            return dict(row)

        row = apply_transition(self._core, write=write)
        if not row:
            return None
        from infractions.signals import withdraw_finding
        with self._core.transaction() as tx:
            open_ones = tx.fetch_all("SELECT id FROM infraction_signals WHERE subject_id = ? AND kind = 'obedience_missed' "
                                     "AND status IN ('waiting', 'judging', 'decided', 'open', 'offered')", (row["id"],))
        for signal in open_ones:
            withdraw_finding(self._core, signal["id"], reason="The wearer said it was done before the deadline.", now=now, cleared_reason="done_in_time", tell=False)
        decision("obedience", "A task said to be done before its deadline (read late) counts as done on the wearer's yes.", task=row["catalog_key"])
        named = task_name(row) or "your task"
        return f"Counted: {named} is done. You told me before the deadline, so it isn't missed."

    def _take_back(self, row: dict) -> None:
        try:
            if row["task_id"] and not self._ports.halted():
                current = self._chaster.current_task(row["lock_id"])
                if current is not None and current.get("id") == row["task_id"]:
                    self._chaster.unassign(row["lock_id"])
        except Exception:
            logger.exception("A cancelled obedience task could not be taken back in Chaster.")

    def _take_lost_answer(self, now: datetime) -> None:
        """D288 (live, 2026-12-23): "I'm alone and ready" got a chat reply, and the task they were waiting for never came. While the question is
        open, what they last said since it was asked still answers it: the bot puts its own slip right, nobody is asked twice."""
        row = self._row_for(self._ports.today(now))
        if row is None or row["status"] != "asking" or row.get("mode") or not row.get("asked_at"):
            return
        with self._core.transaction() as tx:
            said = [r["content"] for r in tx.fetch_all("SELECT content FROM conversation_messages WHERE role = 'user' AND created_at > ? AND created_at <= ? "
                                                       "ORDER BY created_at DESC", (row["asked_at"], _iso(now - LOST_AFTER)))]
        mode = next((m for text in said if len(text or "") <= 160 and (m := alone_in_words(text)) is not None), None)
        if mode is None:
            return
        decision("obedience", "An answer to the alone question had been missed; it is taken now.", action=mode)
        self._answer(row, mode, now)

    def alone_answer(self, user_id: str, text: str, now: datetime):
        """D216: while "Are you alone right now?" is open, "I'm alone now" / "not alone" in his own words answers it like the buttons. None
        otherwise (no open question, or the words say neither), and the message goes on as usual."""
        if user_id != self.user_id:
            return None
        action = alone_in_words(text)
        if action is None and not (asks_about_task(text) or says_ready(text)):
            return None
        row = self._row_for(self._ports.today(now))
        if row is None or row["status"] != "asking":
            return None
        if action is None:
            decision("obedience", "Asked about the task, or ready for it, while the alone question is open; the question is shown again.")
            card, actions = self._ask_card(row, now)
            return OutgoingMessage(text=card.replace("Your task for today is ready.", "Yes, your task for today is ready.", 1), actions=actions)
        decision("obedience", "The alone question was answered in words.", action=action)
        return self.press(user_id=user_id, row_id=row["id"], action=action, now=now)

    def plans_offer(self, user_id: str, now: datetime) -> OutgoingMessage | None:
        """He mentioned plans in the chat: today's open task with the "I have plans" button, or None (nothing open, or not his)."""
        if user_id != self.user_id:
            return None
        row = self._row_for(self._ports.today(now))
        if row is None or row["status"] not in ("planned", "asking", "assigned"):
            return None
        if row["deadline"] and now > _parse_iso(row["deadline"]):
            return None
        what = "Today's task isn't out yet" if row["status"] != "assigned" else "Today's task is still open"
        return OutgoingMessage(
            text=self._honest_day(f"Sounds good, enjoy it. {what}. If your plans leave no time for it, press **{PLANS_LABEL}**: no consequence, "
                                  f"{PAUSED_DAY}, and the task comes back on another day.", now),
            actions=(ActionSpec(action_id=f"obedience:plans:{row['id']}", label=PLANS_LABEL),))

    def correct_to_plans(self, local_date: str, *, reason: str, now: datetime) -> bool:
        """Owner, 2026-11-29 (once, from his wiring): a task that failed as missed although he had said in time that he had a date becomes
        cancelled / plans, like a press would have made it. The original status stays in the event."""
        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT id, status, outcome FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND slot = 0 "
                               "AND status = 'failed' AND outcome = 'missed'", (self.user_id, local_date))
            if row is None:
                return False
            tx.execute("UPDATE obedience_tasks SET status = 'cancelled', outcome = 'plans' WHERE id = ?", (row["id"],))
            write_event(tx, DomainEvent(event_type="obedience.task_corrected", source_module="obedience", occurred_at=now,
                                        payload={"obedience_task_id": row["id"], "from_status": row["status"], "from_outcome": row["outcome"],
                                                 "status": "cancelled", "outcome": "plans", "reason": reason}))
            return True

        done = bool(apply_transition(self._core, write=write))
        if done:
            decision("obedience", "A missed task was corrected to 'I have plans'.", day=local_date, reason=reason)
        return done

    def _carried(self, day: date, mode: str) -> Task | None:
        """Owner, 2026-11-29: the erotic task that came off for his plans comes back on his next day (within PLANS_CARRY_DAYS), once. A
        workout or training session never: the training plan keeps it waiting by itself."""
        lo = (day - timedelta(days=PLANS_CARRY_DAYS)).isoformat()
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT local_date, catalog_key, text, mode FROM obedience_tasks WHERE user_id = ? AND outcome = 'plans' "
                               "AND local_date >= ? AND local_date < ? ORDER BY local_date DESC LIMIT 1", (self.user_id, lo, day.isoformat()))
            if row is None or not row["catalog_key"] or not row["text"]:
                return None
            key = row["catalog_key"]
            if key.startswith(("training:", "workout_", "board:")):
                return None
            given = tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND catalog_key = ? AND local_date > ? AND local_date < ?",
                                 (self.user_id, key, row["local_date"], day.isoformat()))
        if given is not None or (row["mode"] or ALONE) != mode:     # never asked: the full version, so only when he is alone
            return None
        return Task(key, row["text"], "erotic", frozenset(), frozenset({mode}))

    def _run_toy(self, row: dict, now: datetime, *, minutes: int | None = None):
        """Owner, 2026-11-17: "It's in: run it" on an assigned task that uses the Deep Diver. A session shaped for the task, built around his
        own level (`self.toy_levels`), and afterwards "Too weak / Right / Too much" moves that level."""
        if self.toy is None or row["status"] != "assigned" or not uses_toy(row["text"] or ""):
            return "There's nothing to run for this task."
        from toy_control.session import MAX_MINUTES, profile_for
        key = row["catalog_key"] or ""
        full = min(task_minutes(row["text"] or "") or TOY_TASK_MINUTES.get(key, TOY_DEFAULT_MINUTES), MAX_MINUTES)
        minutes = full if minutes is None else min(minutes, full)      # `run toy 45`: what is left of the task, never more than all of it
        # A board task is never asked "are you alone?": he starts it himself in free time ("Doing it now"), so it runs the full pattern
        # (live check, 2026-11-28: the push-ups with the Deep Diver ran 20 minutes of the gentle discreet waves).
        mode = row["mode"] or (ALONE if key.startswith("board:") else DISCREET)
        mode = ALONE if mode == BUSY else mode                          # D231: alone, so a wear task runs its wear pattern
        profile = profile_for(row["catalog_key"] or "", mode, minutes)
        levels = self.toy_levels
        level = levels.level() if levels is not None else 0.5
        user_id, row_id = self.user_id, row["id"]

        def tell(key: str, text: str, actions=()) -> None:
            def write(tx: Transaction, _s: object) -> None:
                enqueue_in_transaction(tx, user_id=user_id, kind="obedience_task", dedupe_key=f"obedience:{key}:{row_id}:{_iso(now)}",
                                       now=now, immediate=True, text=text, actions=actions)
            apply_transition(self._core, write=write)

        def done() -> None:
            if levels is not None:
                tell("toy_done", TOY_ASK, tuple(ActionSpec(action_id=f"obedience:{a}:{row_id}", label=label) for a, label in TOY_ANSWERS))

        def problem(_text: str) -> None:
            # Live, 2026-11-23: "Try again" restarted the whole 90 minutes. It now goes on with what was left of this session.
            played = getattr(self.toy, "played_seconds", lambda: 0.0)()
            left = max(1, math.ceil(minutes - float(played or 0.0) / 60))
            text = TOY_NOT_FOUND if "not found" in (_text or "") else TOY_PROBLEM
            tell("toy_problem", text, (ActionSpec(action_id=f"obedience:toy{left}:{row_id}", label=f"Try again ({left} min)"),))

        recorded = []

        def started() -> None:
            # Live, 2026-11-25 19:29: a session that never reached the toy was recorded and left waiting for feedback. A session is recorded
            # only once the toy is reached, once per run.
            if levels is not None and not recorded:
                recorded.append(levels.record_start(task_ref=row_id, mode=mode, profile=profile, level=level, now=now))
            tell("toy_started", TOY_STARTED, self._toy_buttons(row_id))

        if not self.toy.start(minutes, mode, profile=profile, base=level, on_problem=problem, on_done=done, on_started=started):
            return OutgoingMessage(text="It's already running.", actions=self._toy_buttons(row_id, paused=bool(getattr(self.toy, "paused", lambda: False)())))
        decision("obedience", "The bot is running the toy for a task.", task=row["catalog_key"], minutes=minutes, mode=mode, profile=profile)
        return OutgoingMessage(text=f"Running it for {minutes} minutes; I decide how strong and when. Your task goes on as written. "
                               "Pause or Stop if you need to; the toy's own button always works too.",
                               actions=self._toy_buttons(row_id))

    @staticmethod
    def _toy_buttons(row_id: str, *, paused: bool = False) -> tuple:
        first = ActionSpec(action_id=f"obedience:toygo:{row_id}", label="Continue") if paused else \
            ActionSpec(action_id=f"obedience:toypause:{row_id}", label="Pause")
        return (first, ActionSpec(action_id=f"obedience:toystop:{row_id}", label="Stop"))

    def _toy_unpause(self, row: dict, now: datetime) -> str:
        """Owner, 2026-11-23: the photo deadline moves by the time paused, never past midnight of the task's day. Returns the sentence that
        tells him the new deadline, or "" when nothing moved."""
        since = self._toy_paused.pop(row["id"], None)
        fresh = self._row(row["id"])
        if since is None or fresh is None or fresh["status"] != "assigned" or not fresh["deadline"] or now <= since:
            return ""
        old = _parse_iso(fresh["deadline"])
        day = date.fromisoformat(fresh["local_date"])
        end = (self._ports.midnight(day) if self._ports.midnight is not None
               else datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=timezone.utc))
        deadline = min(old + (now - since), max(old, end))
        if deadline <= old:
            return ""

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET deadline = ? WHERE id = ? AND status = 'assigned' AND deadline = ?",
                              (_iso(deadline), row["id"], fresh["deadline"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_deadline_moved", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "deadline": _iso(deadline), "reason": "toy_paused"}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return ""
        decision("obedience", "A toy pause moved the photo deadline.", task=row["catalog_key"], deadline=_iso(deadline))
        return f" Photo now due by {self._ports.local_clock(deadline)}."

    def _toy_feedback(self, row: dict, action: str, now: datetime) -> str:
        from toy_control.store import FEEDBACK
        if self.toy_levels is None or self.toy_levels.feedback(task_ref=row["id"], answer=FEEDBACK[action], now=now) is None:
            return "Already noted."
        return {"toyweak": "Noted: stronger next time.", "toyright": "Noted. I'll keep it about there and keep nudging it up.",
                "toymuch": "Noted: gentler next time."}[action]

    def _postpone(self, row: dict, now: datetime) -> str:
        """Once per task: the photo deadline moves to POSTPONE from now. A second press, or one after a photo was sent, changes nothing."""
        if self._ports.only_alone(now) and row["status"] == "assigned":
            return self._not_now(row, now)
        if row["postponed_at"]:
            return "You already postponed this one. Do it now, or it counts as missed."
        if row["status"] != "assigned" or not row["deadline"]:
            return "This task can't be postponed now."
        deadline = now + POSTPONE + timedelta(minutes=task_minutes(row["text"] or ""))   # A0: the task still needs its own time
        if not self._ports.free_time(deadline):
            return "Postponing would push it past your free time. Do it now, or it counts as missed."

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET deadline = ?, postponed_at = ? WHERE id = ? AND status = 'assigned' AND postponed_at IS NULL",
                              (_iso(deadline), _iso(now), row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_postponed", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "deadline": _iso(deadline)}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "You already postponed this one. Do it now, or it counts as missed."
        decision("obedience", "An obedience task was postponed once (not alone).", task=row["catalog_key"], deadline=_iso(deadline))
        return f"Postponed once. {'The photo' if self.photos() else 'It'} is now due by {self._ports.local_clock(deadline)}, and there's no second postponement."

    # ------------------------------------------------------------------ reads

    def is_obedience_task(self, task_id: str | None) -> bool:
        if not task_id:
            return False
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE task_id = ?", (task_id,)) is not None

    def has_open_task(self, *, waiting_only: bool = False) -> bool:
        """`waiting_only` (owner, 2026-11-30, for lines): a task whose photo is in, under the community vote, does not count."""
        statuses = "('asking', 'assigned')" if waiting_only else "('asking', 'assigned', 'submitted')"
        with self._core.transaction() as tx:
            return tx.fetch_one(f"SELECT 1 FROM obedience_tasks WHERE user_id = ? AND status IN {statuses}", (self.user_id,)) is not None

    def due_now(self, now: datetime) -> bool:
        """A planned task whose moment has come: lines and recovery offers wait for it (the slot order after a spot check)."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM obedience_tasks WHERE user_id = ? AND status IN ('planned', 'asking') AND planned_at <= ?",
                                (self.user_id, _iso(now))) is not None

    # ------------------------------------------------------------------ internals

    def _row_for(self, day: date) -> dict | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM obedience_tasks WHERE user_id = ? AND local_date = ? AND slot = 0", (self.user_id, day.isoformat()))
        return None if row is None else dict(row)

    EXCUSES = ("plans", "health_or_safety", "exemption")

    def plan_punishment_task(self, day: date, kind: str, text: str, now: datetime) -> str | None:
        """D253: a punishment the keyholder chose (slot PUNISH_SLOT, at most one a day: the first day from `day` on with none). It runs
        like Claude's task: in free time, Chaster task, photo, the usual consequences; nothing about it is erotic. Returns the row id."""
        for offset in range(7):
            d = day + timedelta(days=offset)
            row_id = str(uuid.uuid4())

            def write(tx: Transaction, _s: object, d=d, row_id=row_id) -> bool:
                done = tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) "
                                  "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
                                  (row_id, self.user_id, d.isoformat(), PUNISH_KEY + kind, text, _iso(now), _iso(now), PUNISH_SLOT)).rowcount == 1
                if done:
                    write_event(tx, DomainEvent(event_type="obedience.punishment_planned", source_module="obedience", occurred_at=now,
                                                payload={"obedience_task_id": row_id, "local_date": d.isoformat(), "kind": kind}))
                return done

            if apply_transition(self._core, write=write):
                decision("obedience", "A punishment the keyholder chose was planned.", day=d.isoformat(), kind=kind)
                return row_id
        return None

    def plan_claude_task(self, day: date, text: str, planned_at: datetime, *, reason: str, now: datetime) -> str | None:
        """D224: a task Claude sets for `day` (slot CLAUDE_SLOT, one a day), started at `planned_at` like a board task: Chaster task, photo,
        community vote, the usual consequences. It waits in free time like every task; a wear exemption, a safeword or no free time takes
        it off with no consequence. None when Claude already set one that day, or on a task-free weekday (D272: D136 holds for Claude too)."""
        text = " ".join((text or "").split())
        if not text or day.weekday() in self.task_free_weekdays:
            return None
        row_id = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("INSERT OR IGNORE INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot) "
                              "VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?)",
                              (row_id, self.user_id, day.isoformat(), CLAUDE_KEY, text, _iso(planned_at), _iso(now), CLAUDE_SLOT)).rowcount == 1
            if done:
                write_event(tx, DomainEvent(event_type="obedience.claude_task_planned", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row_id, "local_date": day.isoformat(), "planned_at": _iso(planned_at)}))
            return done

        if not apply_transition(self._core, write=write):
            return None
        decision("obedience", "Claude set a task.", day=day.isoformat(), planned_at=_iso(planned_at), reason=reason)
        return row_id

    def excuse(self, row_id: str, outcome: str, *, reason: str, now: datetime) -> bool:
        """Owner, 2026-12-01 (claude_ops `task-excuse`): an open task comes off with no consequence, as if he had pressed the matching button
        (plans keeps training make-ups owed; health or safety cancels them). Taken back in Chaster first. False when nothing open matches."""
        row = self._row(row_id)
        if outcome not in self.EXCUSES or row is None or row["status"] not in ("planned", "asking", "assigned", "submitted"):
            return False
        self._take_back(row)
        if not self._close(row, "cancelled", outcome, now):
            return False
        decision("obedience", "A task was excused by Claude's review; no consequence.", task=row["catalog_key"], outcome=outcome, reason=reason)
        return True

    def drop_hanging(self, row_id: str, now: datetime) -> bool:
        """D286 (the daily self-check): a task still open long after its time comes off without consequence."""
        row = self._row(row_id)
        if row is None or row["status"] not in ("planned", "asking", "assigned"):
            return False
        self._take_back(row)
        return self._close(row, "cancelled", "own_fault", now)

    def _row(self, row_id: str) -> dict | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM obedience_tasks WHERE id = ?", (row_id,))
        return None if row is None else dict(row)

    def _close(self, row: dict, status: str, outcome: str, now: datetime, *, text: str | None = None, surprise: str | None = None,
               his_word: bool = False) -> bool:
        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE obedience_tasks SET status = ?, outcome = ?, decided_at = ?, surprise = COALESCE(?, surprise) "
                              "WHERE id = ? AND status IN ('planned', 'asking', 'assigned', 'submitted')",
                              (status, outcome, _iso(now), surprise, row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="obedience.task_decided", source_module="obedience", occurred_at=now,
                                            payload={"obedience_task_id": row["id"], "status": status, "outcome": outcome,
                                                     "trust_domain": self.trust_domain} | ({"his_word": True} if his_word else {})))
                if text:
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="obedience_task", dedupe_key=f"obedience:decided:{row['id']}", now=now,
                                           immediate=True, text=text)
            return bool(done)

        return apply_transition(self._core, write=write)

    def _update(self, row_id: str, **fields) -> None:
        def write(tx: Transaction, _s: object) -> None:
            sets = ", ".join(f"{k} = ?" for k in fields)
            tx.execute(f"UPDATE obedience_tasks SET {sets} WHERE id = ?", (*fields.values(), row_id))

        apply_transition(self._core, write=write)

    async def loop(self, clock, *, interval_seconds: float = 120.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The obedience-task pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
