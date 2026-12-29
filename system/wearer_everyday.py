"""
system/wearer_everyday.py

D161 (live, 2026-12-10): what another wearer asks for or mentions in ordinary words (system/wearer_requests.py reads it), carried out through the
modules that own it. Nothing here passes a model.

- `stop_word`: a safeword ends today's open tasks with no consequence and names every way out; it goes before everything else;
- `answer`: a feature on or off, "can I have a task?", "I'm back", "I want to stop", and what D160 reads (gear, kinks, who sets the tasks);
- `notice`: the hours they are alone and their work hours, taken from a message that otherwise goes to the model; the reply then ends with one
  line that says what was saved.

A switch-off still waits 24 hours while locked, a task still needs its photo, an opening is still read from Chaster: these words are only another way
to say the commands.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.decision_log import decision
from infrastructure.pass_errors import log_fallback
from infrastructure.text import plain_text
from schedule_settings.alone import DAY_NAMES
from custom_tasks.service import plan_buttons
from system.gear_talk import mentioned
from training.adjust import flat_walk, without_incline
from training.how_to import asks_how, how_to, says_unfamiliar
from training.plan import short_name
from training.service import named_exercises
from system.seal_check import wants_seal_check
from system.wearer_rules import rule_answer, rule_question
from system.wearer_intent import may_be_a_request
from system.wearer_words import gym_from_words
from obedience.naming import task_name
from system.wearer_requests import (offers_time_for_a_task, finds_tasks_light, wants_more_tasks, AloneWords, alone_from_words, hours_alone, safeword, says_back, never_again, says_done, says_no_time, says_session_done, says_unwell, explains, about_the_plan, says_not_alone, switch_request, wants_a_task, wants_to_stop,
                                    work_hours_from_words)

logger = logging.getLogger("ai_coach_keyholder.system.wearer_everyday")

__all__ = ["Everyday", "ASK_WHEN_ALONE", "STOPPED", "HOURS_FIXED_AT", "ABOUT_PHOTOS"]

# Consent (D161, 2026-12-10): the invitation names the community only for spot checks. Somebody whose limit is "nothing public" must know who sees the photo of an
# erotic task before the first one, so the switch starts them only after a clear yes to this.
ABOUT_PHOTOS = ("one thing to agree to first. Every task ends with a photo in Chaster, and Chaster's community votes on it, so other Chaster users see that "
                "photo. It shows only what the task names, never your face and nothing that identifies you or your home. Is that all right with you?")
# Live, 2026-12-21: a new wearer typed "ye" to an open yes/no card; it closed the card and the "yes" after it went to the model.
_YES = re.compile(r"(?:(?:yes|yeah|yep|yup|yea|ye|ya|sure|ok|okay|of course|absolutely|that'?s|it'?s|that is|it is|i'm|i am|all right|alright|fine|good|agreed?|i agree|with me|by me|with that|"
                  r"(?:i'?m |i am )?ready|i do|i want (?:it|them|that|to)|i would like (?:it|them|that|to)|go ahead|do it|start (?:it|them)|let'?s go|"
                  r"sir|mistress|miss|please|thank you|thanks|no problem|completely|totally|perfectly)\b[\s,.!]*)+")
_QUESTION = re.compile(r"(?:what|how|which|when|why|who|where|can|could|do|does|is|are|will|would)\b", re.IGNORECASE)
_NO = re.compile(r"(?:no|nope|rather not|i'd rather not|i would rather not|i don't want that|not all right|not ok(?:ay)?|i'm not (?:ok(?:ay)?|all right|comfortable) with (?:that|it))"
                 r"(?:[\s,.!]*(?:sir|mistress|miss|thank you|thanks|please))*[\s,.!]*")

HOURS_FIXED_AT = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)        # messages before this were answered by a version that kept no hours

ASK_WHEN_ALONE = ("When are you usually alone? Tell me in your own words, for example \"I'm alone on weekdays from 9 to 3\", and your tasks come only then. "
                  "Until I know, they come in your free time.")
ANSWER_WITHIN = timedelta(hours=24)
STUCK_AFTER = timedelta(minutes=5)            # D173: an answer that arrives decides the plan at once, so a recorded one still waiting after this is lost
WAYS_TO_STOP = ("- One thing only: `features` shows what is on, `<feature> off` ends it (while you're locked I ask again after 24 hours first).\n"
                "- Every lock action: `halt`.\n"
                "- All of it: `leave`. Your lock then goes back to your keyholder, who is asked to unlock it for you.\n"
                "- Out of the device right now: Chaster's own emergency unlock is always yours.")
UNWELL = ("Then today's workout is off. That never counts against you, and it doesn't come back later. Look after yourself first. If it's bad or doesn't get better, see a doctor. "
          "If it keeps happening with one exercise, tell me which one, and I have the plan changed.")
STOPPED = ("Stopped. Today's task is off, and this never counts against you. If something hurts or feels wrong, take it off or out now.\n"
           "To get out of the device: say `wear exemption` and why, or use Chaster's own emergency unlock; you never need my permission for that. "
           "`halt` stops every lock action. Tell me what happened when you want to, not before.")


def _named(words: AloneWords, here: datetime) -> str:
    start, end = (t.strftime("%H:%M") for t in words.hours)
    if words.weekly:
        days = [DAY_NAMES[int(d)] for d in words.days]
        who = ("every day" if len(days) == 7 else "Monday to Friday" if words.days == ("0", "1", "2", "3", "4") else
               days[0] if len(days) == 1 else ", ".join(days[:-1]) + " and " + days[-1])
        return f"{who}, {start} to {end}"
    when = {here.date(): "today", here.date() + timedelta(days=1): "tomorrow"}
    said = [when.get(date.fromisoformat(d), f"on {date.fromisoformat(d):%A}") for d in words.days]
    return f"{' and '.join(said)} until {end}" if words.days == (here.date().isoformat(),) else f"{' and '.join(said)}, {start} to {end}"


# Owner, 2026-12-21: a wearer's yes that the bot lost is applied, never asked again; the photos are told, and saying no stays open to them.
TOLD_ON = ("Your erotic tasks are on now, as you said: one a day, shown in Chaster. Each one ends with a photo in Chaster, and Chaster's community votes "
           "on it, so other Chaster users see that photo. It shows only what the task names, never your face and nothing that identifies you or "
           "your home. If that isn't all right with you, say `erotic tasks off`; that never counts against you. ")
NO_PHOTOS_ON = "Good. Erotic tasks are on: one a day, shown in Chaster. No photo: you tell me when it's done, and I take your word for it. "
# The owner switched the photos off for them (D162): said once, at the next start.
NO_PHOTOS_NOW = ("A change to your tasks: no photos any more, and nobody votes on them. When you've done a task, say so here or mark it as done in Chaster. "
                 "I take your word for it, so be honest with me.")


# D284 (live, 2026-12-23): "Should I do the ones from yesterday?" was labelled as done.
_ASKS_WHETHER = re.compile(r"\b(?:should|shall|must|can|may|could) i\b|\bdo i (?:have|need|still)\b")
# D198 (live, 2026-12-13: a workout done the day before was taken for today's, and today's was asked about): a message about another day.
_ANOTHER_DAY = re.compile(r"\b(?:yesterday|yesterday's|last night|the other day|the day before|(?:mon|tues|wednes|thurs|fri|satur|sun)day(?:'s)?|"
                          r"last (?:week|weekend))\b")


# D315 (owner, 2026-12-29): a new wearer's tasks are off until they ask for them, and nobody told them so. Asked once, with what a yes means.
FIRST_TASKS = ("Do you want erotic tasks from me? At most one a day, only while you're alone, made from what you told me you like and never from your limits. "
               "Once they're on, one you leave undone counts as missed. You can switch them off whenever you like, and a no never counts against you.")
NO_FIRST_TASKS = "Then no erotic tasks, and that's fine. If you change your mind, just tell me."

# D164: what the model thinks they meant, put as a question; only a yes does it. (label: (question, the feature command or None))
MEANT = {
    "TASKS_ON": ("Do you want your erotic tasks to start?", "erotic tasks on"), "TASKS_OFF": ("Do you want your erotic tasks to stop?", "erotic tasks off"),
    "WORKOUTS_ON": ("Do you want workouts from me?", "workouts on"), "WORKOUTS_OFF": ("Do you want the workouts to stop?", "workouts off"),
    "FIRST_TASKS": (FIRST_TASKS, "erotic tasks on"),
    "WANT_TASK": ("Do you want a task now?", None), "TASK_DONE": ("Have you done your task?", None),
    "CANT_NOW": ("Is somebody with you, so you can't do the task now?", None), "TASK_DISLIKED": ("Should I never give you your last task again?", None),
}


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


class Everyday:
    def __init__(self, *, user_id: str, features: Callable[[str, str, datetime], str | None], feature_on: Callable[[str], bool], own, schedule, alone,
                 local: Callable[[datetime], datetime], day_start: time = time(7, 0),
                 why_no_tasks: Callable[[], str | None] = lambda: None) -> None:
        """`features`: the feature and schedule commands; `own`: OwnWords (D160); `schedule`, `alone`: ScheduleSettings and AloneSettings."""
        self._user, self._features, self._on, self._own = user_id, features, feature_on, own
        self._schedule, self._alone, self._local, self._day_start, self._why_no_tasks = schedule, alone, local, day_start, why_no_tasks
        self.obedience = None                    # obedience.service.ObedienceTasks, once it runs
        self.exemptions = None                   # exemptions.service.ExemptionService
        self._asked_at: datetime | None = None   # when they were last asked when they are alone
        self.signals = None                      # D174: infractions.signals.InfractionSignals, for an explanation in their own words
        self._why: tuple[str, str, str, str] | None = None
        self.last_choice: Callable[[str], tuple[str, datetime] | None] | None = None       # D173: their last typed answer by its prefix
        self.start_workouts: Callable[[datetime], object] | None = None      # D172: the `workouts` switch, after their yes to the plan
        self.set_tasks: Callable[[bool, datetime], object] | None = None     # writes the `erotic tasks` switch after the answer about the photos
        self.photos: Callable[[], bool] = lambda: True                       # D162: False when their tasks need no photo: nothing to agree to
        self.rules: Callable[[], object] | None = None                       # `()` -> system.wearer_rules.RuleFacts
        self.release_status: Callable[[str, str, datetime], object] | None = None
        self.meaning: Callable[[str], str | None] | None = None              # D164: text -> a label of system/wearer_intent.py; None: no model
        self.let_out: Callable[[datetime], object] | None = None             # D164: the ways to be let out, when they ask in unusual words
        self.custom = None                       # D172: custom_tasks.service.CustomTasks, for their training plan
        self.interview = None                    # D170: custom_tasks/training_interview.py TrainingInterview
        self.seal = None                         # D168: system/seal_check.py SealCheck
        self.gear = None                         # D165: system/gear_talk.py GearTalk, asks whether gear they mention goes on their list
        self._open_meant: tuple[str, str] | None = None   # (card, label): the question "is that what you mean?" that is open
        self._closed: set[str] = set()           # D198: cards closed while this process runs
        self.forget_options: Callable[[str], object] | None = None          # D198: card -> its typed options (Chaster) are withdrawn
        self._asked_photos = False               # the question about the photos is open; ordinary conversation closes it (the buttons stay)

    # D198 (live, 2026-12-13: a wearer's typed yes to such a question came while the PC was off, and after the restart it got "That question is closed"):
    # the card names its question, so a yes to it still works after a restart. A card closed unanswered while the process runs stays closed, and its typed
    # options go with it, so a later "yes" to the conversation is never taken for it.
    @property
    def _meant(self) -> tuple[str, str] | None:
        return self._open_meant

    @_meant.setter
    def _meant(self, value: tuple[str, str] | None) -> None:
        old, self._open_meant = self._open_meant, value
        if old is not None and (value is None or value[0] != old[0]):
            self._closed.add(old[0])
            if self.forget_options is not None:
                try:
                    self.forget_options(old[0])
                except Exception:
                    log_fallback(logger, "The typed options of a closed question could not be withdrawn; a later yes gets 'closed'.")

    def _lost(self, row_id: str, now: datetime) -> tuple[str, str] | None:
        """A card asked before this process started, when what it asks is still possible (and, for a done task, it is still the same task)."""
        if row_id in self._closed or len(row_id) <= 37:
            return None
        rest = row_id[37:]
        for label in MEANT:
            key = label.lower().replace("_", "-")
            if rest != key and not rest.startswith(key + "-"):
                continue
            task = rest[len(key) + 1:].split("-")[0]
            if label == "TASK_DONE" and self._said_in_time(row_id) is not None:
                return row_id, label                                        # D203: its task may be decided since; the yes still counts from then
            if not self._possible(label, now):
                return None
            if task and not str((self.obedience.open_task() or {}).get("id") or "").startswith(task):
                return None
            return row_id, label
        return None

    # ------------------------------------------------------------------ a safeword

    def _is_safeword(self, text: str) -> bool:
        return safeword(text)

    def stop_word(self, user_id: str, text: str, now: datetime) -> str | None:
        if user_id != self._user or not self._is_safeword(text):
            return None
        ended = False
        if self.obedience is not None:
            try:
                ended = self.obedience.stop_today(now)
            except Exception:
                logger.exception("The open task could not be ended after a safeword; the answer still goes out.")
        decision("settings", "The wearer used a safeword; today's open tasks ended with no consequence.", tasks_ended=ended)
        return STOPPED

    # ------------------------------------------------------------------ the commands, in ordinary words

    def command(self, user_id: str, text: str, now: datetime) -> str | None:
        """The exact feature and schedule commands; erotic tasks start only after the answer about who sees the photos."""
        if user_id == self._user and self.custom is not None and " ".join((text or "").lower().split()) == "workouts on" and (waiting := self.custom.waiting_plan()) is not None:
            return OutgoingMessage(text=self.custom.command(user_id, "training plan", now), actions=plan_buttons(waiting))
        if (user_id == self._user and self.interview is not None and " ".join((text or "").lower().split()) == "workouts on" and not self._on("workouts")
                and (asked := self.interview.start(now)) is not None):
            return asked
        if (user_id == self._user and self.set_tasks is not None and " ".join((text or "").lower().split()) == "erotic tasks on"
                and not self._on("erotic_tasks") and self._why_no_tasks() is None):
            if not self.photos():
                self.set_tasks(True, now)
                return NO_PHOTOS_ON + self._when_they_come(now)
            return self.ask_about_photos("Good. Before the first one, ")
        return self._features(user_id, text, now)

    def ask_about_photos(self, lead: str) -> OutgoingMessage:
        self._asked_photos = True
        card = str(uuid4())
        return OutgoingMessage(text=lead + ABOUT_PHOTOS, actions=(ActionSpec(action_id=f"wearer:votes_yes:{card}", label="Yes, that's fine", style="primary"),
                                                                  ActionSpec(action_id=f"wearer:votes_no:{card}", label="No")))

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        """The two buttons under that question (typed as 1 or 2 in Chaster), and under "is that what you mean?" (D164)."""
        if action in ("gear_yes", "gear_no") and self.gear is not None:
            return self.gear.press(user_id=user_id, row_id=row_id, action=action, now=now)
        if user_id == self._user and action in ("plan_yes", "plan_change", "plan_no") and self.custom is not None:
            return self._about_the_plan(action, now) if str(self.custom.waiting_plan()) == row_id else "That plan isn't waiting any more. `training plan` shows yours."
        if user_id == self._user and action == "training_no" and self.interview is not None:
            return self.interview.decline(now)
        if user_id == self._user and action.startswith("seal_") and self.seal is not None:
            return self.seal.press(row_id=row_id, action=action, now=now)
        if user_id == self._user and action in ("why_yes", "why_no") and self.signals is not None:
            return self._that_is_why(row_id, action, now)
        if user_id == self._user and action in ("meant_yes", "meant_no"):
            meant, self._meant = self._meant, None
            if meant is None:
                meant = self._lost(row_id, now)
                if meant is not None:
                    decision("settings", "A typed answer to a question asked before the restart was taken.", label=meant[1])
            if meant is None or meant[0] != row_id:
                return "That question is closed. Just tell me again."
            if action == "meant_yes" and meant[1] == "TASK_DONE" and (said := self._said_in_time(row_id)) is not None:
                return self.obedience.done_in_time(said[0], said[1], now) or "That question is closed. Just tell me again."
            if action == "meant_no" and meant[1] == "FIRST_TASKS":
                decision("settings", "The wearer does not want erotic tasks; they stay off.")
                return NO_FIRST_TASKS
            return self._do(meant[1], now) if action == "meant_yes" else "Then I misread you. Tell me in other words."
        if user_id != self._user or action not in ("votes_yes", "votes_no") or self.set_tasks is None:
            return "That isn't one of the options."
        self._asked_photos = False
        if action == "votes_no":
            self.set_tasks(False, now)
            decision("settings", "The wearer does not want task photos shown to the community; erotic tasks stay off.")
            return ("Then there are no erotic tasks; that never counts against you. Check-ins and everything else go on as before. If you change your mind, say "
                    "`erotic tasks on`.")
        if (why := self._why_no_tasks()) is not None:
            return why
        self.set_tasks(True, now)
        decision("settings", "The wearer agreed that Chaster's community votes on the photos of erotic tasks; erotic tasks are on.")
        return "Good. Erotic tasks are on: one a day, shown in Chaster. " + self._when_they_come(now)

    def _when_they_come(self, now: datetime) -> str:
        here = self._local(now)
        if not self._alone.hours.weekly() and not self._alone.hours.known(here.date()):
            return self.ask_when_alone(now)
        hours = self._alone.hours.get(here.date())
        if hours is None or here.time().replace(tzinfo=None) >= hours[1]:
            return "It comes only while you're alone; `schedule alone` shows when that is."
        return f"Today's comes while you're alone, before {hours[1]:%H:%M}."

    def ask_when_alone(self, now: datetime) -> str:
        self._asked_at = now
        return ASK_WHEN_ALONE

    def answer(self, user_id: str, text: str, now: datetime):
        """The reply (text or OutgoingMessage) when the message is such a request; None for any other message."""
        if user_id != self._user or not isinstance(text, str):
            return None
        if self.gear is not None and (said := self.gear.answer(user_id, text, now)) is not None:
            return said
        if self._asked_photos:
            first, *rest = re.split(r"(?<=[.!\n])\s*", text.strip(), maxsplit=1)
            folded = " ".join(plain_text(first).split())
            said = "votes_no" if _NO.fullmatch(folded) is not None else "votes_yes" if _YES.fullmatch(folded) is not None else None
            if said is not None:                                        # "Yes, that's fine. I'm alone on weekdays from 9 to 3."
                reply, left = self.press(user_id=user_id, row_id="photos", action=said, now=now), (rest[0].strip() if rest else "")
                more = self._handled(user_id, left, now) if left else None
                return reply if more is None else f"{reply}\n\n{getattr(more, 'text', more)}"
        if self._meant is not None and len(text) <= 80:
            folded = " ".join(plain_text(text).split())
            said = "meant_no" if _NO.fullmatch(folded) is not None else "meant_yes" if _YES.fullmatch(folded) is not None else None
            if said is None and self._meant[1] == "TASK_DONE" and says_done(text, workout=True):
                said = "meant_yes"                                          # D203: "Yes Sir, my upper body workout is done" answers "is it done?"
            if said is not None:
                return self.press(user_id=user_id, row_id=self._meant[0], action=said, now=now)
        if self._why is not None and len(text) <= 80:                        # D178: a typed yes or no, where the buttons aren't numbers
            folded = " ".join(plain_text(text).split())
            said = "why_no" if _NO.fullmatch(folded) is not None else "why_yes" if _YES.fullmatch(folded) is not None else None
            if said is not None:
                return self.press(user_id=user_id, row_id=self._why[0], action=said, now=now)
        told = self.interview.answer(user_id, text, now) if self.interview is not None and switch_request(text) is None else None
        reply = told if told is not None else self._handled(user_id, text, now)
        if reply is None:
            # Live, 2026-12-20: "what other tasks are there" between "Do you want your erotic tasks to start?" and "yes i am ready" closed the
            # card, and the yes went to the model. A question answers nothing, so an open yes/no card stays open across one.
            asking = _QUESTION.match(" ".join(plain_text(text).split())) is not None or text.rstrip().endswith("?")
            keep = self._meant if asking else None
            self._asked_photos, self._why = False, None
            self._meant = keep
            reply = self._what_they_mean(text, now)
        return reply

    # ------------------------------------------------------------------ any other wording (D164)

    def _what_they_mean(self, text: str, now: datetime) -> OutgoingMessage | None:
        """A message none of the readers knows, but which may ask for something: the model names one label and the wearer is asked whether that is it. Only what
        is possible now is asked; a failure or a doubt leaves it an ordinary message."""
        if self.meaning is None or not may_be_a_request(text):
            return None
        try:
            label = self.meaning(text)
        except Exception:
            log_fallback(logger, "What the wearer meant could not be read; it stays an ordinary message.")
            return None
        if label == "LET_OUT" and self.let_out is not None:
            return self.let_out(now)                                        # it only shows the ways; their buttons decide
        if label not in MEANT or not self._possible(label, now):
            return None
        if label == "TASK_DONE" and (_ANOTHER_DAY.search(plain_text(text)) is not None or _ASKS_WHETHER.search(plain_text(text)) is not None):
            return None                                                     # D198: a workout of another day is not today's task
        card = f"{uuid4()}-{label.lower().replace('_', '-')}"
        if label == "TASK_DONE":                                            # D203: and when it was said, so a late yes still counts from then
            card += "-" + str((self.obedience.open_task() or {}).get("id") or "")[:8] + f"-{int(now.timestamp())}"
        self._meant = (card, label)
        decision("settings", "The wearer is asked whether a message meant a request.", label=label)
        question = MEANT[label][0]
        if label == "TASK_DONE" and (named := task_name(self.obedience.open_task())) is not None:
            question = f"{named[0].upper()}{named[1:]}: is it done?"          # D191: which task, in plain words
        return OutgoingMessage(text=question, actions=(ActionSpec(action_id=f"wearer:meant_yes:{card}", label="Yes", style="primary"),
                                                             ActionSpec(action_id=f"wearer:meant_no:{card}", label="No")))

    def first_tasks(self) -> OutgoingMessage | None:
        """D315: the one question whether erotic tasks should start; None when they are on or can't be given. The card stands on its own: a yes to
        something else before it is delivered never answers it."""
        if self.set_tasks is None or self._on("erotic_tasks") or self._why_no_tasks() is not None:
            return None
        card = f"{uuid4()}-first-tasks"
        return OutgoingMessage(text=FIRST_TASKS, actions=(ActionSpec(action_id=f"wearer:meant_yes:{card}", label="Yes", style="primary"),
                                                          ActionSpec(action_id=f"wearer:meant_no:{card}", label="No")))

    def ask_again(self, label: str, question: str, now: datetime) -> OutgoingMessage | None:
        """A yes/no card asked again by code (a yes that was lost); None when it no longer applies."""
        if label not in MEANT or not self._possible(label, now):
            return None
        card = f"{uuid4()}-{label.lower().replace('_', '-')}"
        self._meant = (card, label)
        decision("settings", "A question whose yes was lost is asked again.", label=label)
        return OutgoingMessage(text=question, actions=(ActionSpec(action_id=f"wearer:meant_yes:{card}", label="Yes", style="primary"),
                                                       ActionSpec(action_id=f"wearer:meant_no:{card}", label="No")))

    def apply_lost(self, label: str, now: datetime):
        """Owner, 2026-12-21: a yes the wearer gave and the bot lost is acted on, not asked again. The reply to tell them; None when it no
        longer applies."""
        if label not in MEANT or not self._possible(label, now):
            return None
        decision("settings", "A yes the wearer gave earlier and the bot lost is applied.", label=label)
        if label != "TASKS_ON":
            return self._do(label, now)
        if self.set_tasks is None or self._why_no_tasks() is not None:
            return None
        self.set_tasks(True, now)
        if not self.photos():
            return NO_PHOTOS_ON.replace("Good. Erotic", "As you said, erotic") + self._when_they_come(now)
        return TOLD_ON + self._when_they_come(now)

    def lost_yes(self, messages: list[tuple[datetime, str, str]]) -> str | None:
        """The label of a yes/no card the wearer answered yes to in `messages` (role, text) while it was no longer open; None otherwise."""
        asked = {MEANT[label][0]: label for label in ("TASKS_ON", "WORKOUTS_ON")}
        label = None
        for _at, role, text in messages:
            if role == "assistant":
                label = asked.get(text.strip(), label)
            elif label is not None and len(text) <= 120:
                folded = " ".join(plain_text(text).split())
                if _YES.fullmatch(folded) is not None or re.search(r"\b(?:i do|i want (?:it|them|my)|yes)\b", folded) and _NO.search(folded) is None:
                    return label
        return None

    def _said_in_time(self, card: str) -> tuple[str, datetime] | None:
        """D203: (task id prefix, when the wearer said it was done) from a done card, when its task has been decided as missed since; else None."""
        tail = card[37:].split("-")
        if self.obedience is None or not hasattr(self.obedience, "done_in_time") or len(tail) != 4 or tail[:2] != ["task", "done"] or not tail[3].isdigit():
            return None
        open_task = self.obedience.open_task()
        if open_task is not None and str(open_task.get("id") or "").startswith(tail[2]):
            return None                                                     # still open: the usual "done" path
        return tail[2], datetime.fromtimestamp(int(tail[3]), tz=timezone.utc)

    def _possible(self, label: str, now: datetime) -> bool:
        if label in ("TASKS_ON", "TASKS_OFF", "FIRST_TASKS"):
            return self._on("erotic_tasks") == (label == "TASKS_OFF")
        if label in ("WORKOUTS_ON", "WORKOUTS_OFF"):
            return self._on("workouts") == (label == "WORKOUTS_OFF")
        if self.obedience is None:
            return False
        if label == "TASK_DONE":
            return not self.photos() and self.obedience.open_task() is not None
        if label == "CANT_NOW":
            return self.obedience.has_task_now() and self._alone.hours.settled(self._local(now).date())
        if label == "TASK_DISLIKED":
            return str(self.obedience.last_task_key() or "").startswith("kink:")
        return self._on("erotic_tasks") and not self.obedience.has_task_now()

    def _do(self, label: str, now: datetime):
        words = MEANT[label][1]
        if words is not None:
            return self.command(self._user, words, now)
        if label == "WANT_TASK":
            return self._a_task(self._user, now)
        if label == "TASK_DONE":
            task = self.obedience.open_task()
            return "That task is already decided." if task is None else self.obedience.press(user_id=self._user, row_id=task["id"], action="done", now=now)
        if label == "TASK_DISLIKED":
            return self._never_again(now) or "I can't tell which task you mean. `kink tasks` lists them, and `kink reject <number>` removes one."
        return self._company(now) or "There's no task open now, so nothing counts against you."

    def _never_again(self, now: datetime) -> str | None:
        key = self.obedience.last_task_key() if self.obedience is not None else None
        said = self._own.never_again(key, now) if key is not None and self._own is not None else None
        return None if said is None else "Gone for good: I'll never give you that one again. `kink tasks` shows the ones that are left."

    def _handled(self, user_id: str, text: str, now: datetime):
        if says_back(text) and self.exemptions is not None and (running := self.exemptions.in_force(user_id)) is not None:
            return self.exemptions.end_early(user_id, running, now)
        if wants_to_stop(text):
            return "You can stop at any time and you don't need a reason.\n" + WAYS_TO_STOP
        if self.seal is not None and wants_seal_check(text):
            return self.seal.start(now)
        switch = switch_request(text)
        if switch is not None:
            return self.command(user_id, f"{switch[0]} {switch[1]}", now)
        if wants_a_task(text) or wants_more_tasks(text):
            return self._a_task(user_id, now)
        if finds_tasks_light(text) and self.obedience is not None and self._on("erotic_tasks") and (offer := self.obedience.door_now(now)) is not None:
            return offer                                            # D271: only ever an optional one
        if self.custom is not None and self.custom.waiting_plan() is not None and (answer := about_the_plan(text)) is not None:
            return self._about_the_plan(answer, now, text)
        if (sets := self._sets(user_id, text, now)) is not None:
            return sets
        if (how := self._how(text)) is not None:
            return how
        if self.obedience is not None and self._on("workouts") and says_unwell(text) and self.obedience.rest_today(now):
            return UNWELL
        if self.obedience is not None and self._on("workouts") and says_no_time(text) and (offer := self.obedience.move_offer(now)) is not None:
            return offer
        if (self.obedience is not None and not self.photos() and (task := self.obedience.open_task()) is not None
                and says_done(text, workout=str(task.get("catalog_key") or "").startswith("training:"))):
            return self.obedience.press(user_id=user_id, row_id=task["id"], action="done", now=now)
        if never_again(text) and (gone := self._never_again(now)) is not None:
            return gone
        if self.obedience is not None and says_not_alone(text) and self._alone.hours.settled(self._local(now).date()):
            off = self._company(now)
            if off is not None:
                return off
        if (asked := self._is_that_why(text)) is not None:
            return asked
        answered = self._answer_to_the_question(text, now) or self._about_the_rules(user_id, text, now)
        if answered is not None:
            return answered
        return self._own.command(user_id, text, now) if self._own is not None else None

    def _is_that_why(self, text: str) -> OutgoingMessage | None:
        """D174: a question about something missed is open, and they say why without pressing Explain first. They are asked whether that is their answer."""
        open_one = self.signals.get_open_question(self._user) if self.signals is not None and explains(text) else None
        if open_one is None:
            return None
        signal_id, stage, about = open_one
        card = str(uuid4())
        self._why = (card, signal_id, stage, text)
        return OutgoingMessage(
            text=f"Is that your {'answer' if stage == 'explain' else 'appeal'} to this? {about}",
            actions=(ActionSpec(action_id=f"wearer:why_yes:{card}", label="Yes, that's what happened", style="primary"),
                     ActionSpec(action_id=f"infraction:hyes:{signal_id}", label="It was a health or safety need"),
                     ActionSpec(action_id=f"wearer:why_no:{card}", label="No, I'm just telling you")))

    def _that_is_why(self, row_id: str, action: str, now: datetime):
        why, self._why = self._why, None
        if why is None or why[0] != row_id:
            return "That question is closed. Just tell me again."
        if action == "why_no":
            return "Then it stays a conversation. The question is still open, and I'd like an answer to it."
        _card, signal_id, stage, text = why
        armed = self.signals.press(user_id=self._user, signal_id=signal_id, action=stage, now=now)
        return self.signals.capture(self._user, text, now) or armed

    def _about_the_plan(self, action: str, now: datetime, text: str = "") -> str:
        """D172: the answer to the training plan they were sent. Yes also starts the workouts: that is what they said yes to."""
        if action == "plan_yes":
            self.custom.decide_plan(True, now)
            if self.start_workouts is not None:
                self.start_workouts(now)
            return ("Good. It's your plan now. On a training day I send you the session in the morning, and you do it when it suits you that day. Tell me when you've done it, and what you "
                    "managed. Something hurts? Stop and tell me; that never counts against you." + self._how_it_works())
        self.custom.decide_plan(False, now)
        if self.interview is None:
            return "Then that plan is gone."
        return self.interview.change_in_words(text, now) if action == "plan_change" else self.interview.decline(now)

    def _how_it_works(self) -> str:
        plan = self.custom.training_plan()
        known = next((short_name(e) for e in plan.exercises.values() if how_to(e.name)), None) if plan is not None else None
        return "" if known is None else f" The first time an exercise comes up, I explain how it's done. You can also ask me any time: \"How do I do the {known.lower()}?\""

    def _how(self, text: str) -> str | None:
        """D173: how an exercise of their plan is done, also while the plan still waits for their answer."""
        plan = self.custom.training_plan() or self.custom.plan_to_decide() if self.custom is not None else None
        if plan is None:
            return None
        if says_unfamiliar(text):
            return "That's no problem." + self._how_it_works() if self.custom.training_plan() is not None else None
        if not asks_how(text):
            return None
        said = [f"{plan.exercises[key].name}: {how}" for key in named_exercises(plan, text) if (how := how_to(plan.exercises[key].name)) is not None]
        return "\n".join(said) if said else None

    def finish_plan_answer(self, now: datetime) -> None:
        """D173 (live, 2026-12-11): a typed answer to the plan that was recorded but never carried out is carried out, and they are told. Nothing to do otherwise:
        an answer that arrives decides the plan at once."""
        number = self.custom.waiting_plan() if self.custom is not None and self.last_choice is not None else None
        chosen = self.last_choice("wearer:plan_") if number is not None else None
        if chosen is None or chosen[0].rpartition(":")[2] != str(number) or now - chosen[1] < STUCK_AFTER:
            return
        said = self._about_the_plan(chosen[0].split(":")[1], now)
        decision("training", "A recorded answer to the training plan was carried out late.", action=chosen[0])
        self.custom.tell(f"custom_tasks:plan:{number}:answer", said, now)

    def _sets(self, user_id: str, text: str, now: datetime) -> str | None:
        """D172: "Done. Goblet squats 20 lb 12, 10, 10": the sets are kept, and the session that is out counts as done when they say so."""
        training = getattr(self.obedience, "training", None) if self.obedience is not None else None
        said = training.log_in_words(user_id, text, now) if training is not None and self._on("workouts") else None
        if said is None:
            return None
        task = self.obedience.open_task()
        if task is None or not str(task.get("catalog_key") or "").startswith("training:") or self.photos():
            return said
        if not says_session_done(text):
            return f"{said}\nTell me when the whole session is done."
        done = self.obedience.press(user_id=user_id, row_id=task["id"], action="done", now=now)
        return f"{getattr(done, 'text', done)}\n{said}"

    def _company(self, now: datetime) -> str | None:
        """D163: somebody is home. The rest of today counts as not alone, and the task that is asked about or out comes off. None when none is."""
        if not self.obedience.has_task_now():
            return None
        self._alone.set({self._local(now).date().isoformat(): None}, now)
        said = self.obedience.not_alone(now)
        return None if said is None else f"{said} If you're alone again today, tell me until when."

    def _about_the_rules(self, user_id: str, text: str, now: datetime) -> str | None:
        topic = rule_question(text) if self.rules is not None else None
        if topic is None:
            return None
        said = rule_answer(topic, self.rules())
        if topic == "release" and self.release_status is not None:
            held = self.release_status(user_id, "what is holding my release", now)        # what it already answers today, in its own words
            if held is not None and getattr(held, "text", None):
                said = f"{said}\n\n{held.text}"
        return said

    def _a_task(self, user_id: str, now: datetime) -> str | OutgoingMessage | None:
        if self.obedience is None or not self._on("erotic_tasks"):
            return self._own.about_tasks() if self._own is not None else None
        if (offer := self.obedience.door_now(now)) is not None:              # D271: they aren't alone today: a quiet one, optional
            return offer
        today = self.obedience.task_now(now)
        if today.startswith("Only in your free time"):              # a work day: possible all the same while they are alone
            self._asked_at = now
            return ("That's inside your work day. If you're alone now, tell me until when (\"I'm home alone until 3\") and ask again; it needs about an hour. "
                    "Otherwise it comes in your free time.")
        if not today.startswith("You've had"):
            return today
        return self.obedience.extra_task_command(user_id, "extra task", now)

    def _answer_to_the_question(self, text: str, now: datetime) -> str | None:
        """"Weekdays 9 to 3" right after they were asked when they are alone."""
        if self._asked_at is None or now - self._asked_at > ANSWER_WITHIN or len(text or "") > 160 or (text or "").rstrip().endswith("?"):
            return None
        here = self._local(now)
        if alone_from_words(text, here, day_start=self._day_start) is not None:
            found = alone_from_words(text, here, day_start=self._day_start)
        else:
            found = hours_alone(text, here, day_start=self._day_start)
        if found is None:
            return None
        self._asked_at = None
        self._alone.set({d: found.hours for d in found.days}, now)
        return f"Saved: you're alone {_named(found, here)}. Your tasks come only then. `schedule alone` shows and changes it."

    def gear_again(self, messages: list[tuple[datetime, str]], known: set[str], now: datetime) -> str | None:
        """D165, once: `gear add` messages with several pieces, which an older version did not understand. Saves what is new and gives the text that
        tells them. `known`: pieces that were ever on their list, so nothing they took off comes back."""
        if self.obedience is None:
            return None
        new: list[str] = []
        for _at, text in messages:
            if re.match(r"\s*gear\s+add\b", text, re.IGNORECASE) is not None:
                new += [p for p, _word in mentioned(text) if p not in known and p not in new]
        if not new:
            return None
        for piece in new:
            self.obedience.set_gear(piece, 1, now)
        lines = [f"On your gear list now: {_listed([self.obedience.gear_name(p) for p in new])}, for your tasks.",
                 "From now on you don't need a command for that. Just mention a piece you have, and I ask whether to add it."]
        return "\n".join([*lines, *(self._own.what_fits() if self._own is not None else [])])

    # ------------------------------------------------------------------ what a message mentions

    def notice(self, user_id: str, text: str, now: datetime, *, at: datetime | None = None) -> str | OutgoingMessage | None:
        """What goes below the reply: one line for the hours saved from this message, and the question about gear they mentioned (D165). None when
        there is neither. `at`: when they wrote it, for an older message."""
        if user_id != self._user:
            return None
        saved = [line for line in (self._hours_notice(user_id, text, now, at=at), self._plan_notice(text, now), self.offered(text, now, at=at)) if line is not None]
        hours = "\n".join(saved) or None
        asked = self.gear.notice(user_id, text, now, sure=tuple(gym_from_words(text))) if self.gear is not None else None
        if asked is None:
            return hours
        return asked if hours is None else replace(asked, text=f"{hours}\n{asked.text}")

    def offered(self, text: str, now: datetime, *, at: datetime | None = None) -> str | None:
        """D311 (live, 2026-12-28): they said a task could come today until a time, and only the model answered. Those hours are kept for today and
        today's task is planned inside them; it still asks first whether they are alone. None when there is no such offer or no task can come."""
        here = self._local(now)
        hours = offers_time_for_a_task(text, here, day_start=self._day_start)
        if (hours is None or self.obedience is None or not self._on("erotic_tasks") or self._alone.hours.covers(here)
                or self._local(at or now).date() != here.date() or not self.obedience.day_is_free(now)):
            return None
        self._alone.set({here.date().isoformat(): hours}, now)
        if not self.obedience.plan_today(now):
            return None
        decision("obedience", "The wearer offered time for a task today; one is planned.", until=f"{hours[1]:%H:%M}")
        return f"(You offered, so a task comes today, before {hours[1]:%H:%M}. I ask first whether you're alone.)"

    def _plan_notice(self, text: str, now: datetime) -> str | None:
        """D180: what their machine can't do changes the plan's wording at once, not only today's session."""
        if not self.fit_plan(text, now):
            return None
        return "(Saved: from now on your plan says a brisk walk instead of the uphill one.)"

    def fit_plan(self, text: str, now: datetime) -> bool:
        if self.custom is None or not without_incline(text) or not self.custom.adjust_plan(flat_walk, now):
            return False
        decision("settings", "The wearer's treadmill has no incline; their plan has a brisk walk now.")
        return True

    def take_gym(self, text: str, now: datetime) -> list[str]:
        """D163: the gym pieces named in a message that aren't known yet, saved; their names."""
        return self._take(gym_from_words(text), now)

    def _take(self, found: list[str], now: datetime) -> list[str]:
        if self.obedience is None:
            return []
        owned = self.obedience.owned_gear()
        new = [piece for piece in found if piece not in owned]
        for piece in new:
            self.obedience.set_gear(piece, 1, now)
        return [self.obedience.gear_name(piece) for piece in new]

    def _hours_notice(self, user_id: str, text: str, now: datetime, *, at: datetime | None = None) -> str | None:
        here, out = self._local(at or now), []
        found = alone_from_words(text, here, day_start=self._day_start)
        if found is not None:
            today = self._local(now).date().isoformat()
            days = {d: found.hours for d in found.days if len(d) == 1 or d >= today}
            if days and self._alone.set(days, now):
                self._asked_at = None
                out.append(f"you're alone {_named(found, here)}, and tasks come only while you are")
        hours = work_hours_from_words(text)
        if hours is not None and not self._schedule.ends.all():              # only until they set their own week
            said = self._schedule.command(user_id, f"schedule weekdays {hours[1]:%H:%M}", now) or ""
            if said.startswith("Done."):
                out.append(f"your work day ends at {hours[1]:%H:%M}, Monday to Friday")
        if not out:
            return None
        return f"(Saved: {'; '.join(out)}. `schedule` shows and changes it.)"

    def read_again(self, messages: list[tuple[datetime, str]], now: datetime) -> str | None:
        """D163, once: everything they wrote, read again for what an older version had no place for (new areas, their home gym). Saves it and gives
        the text that tells them how their tasks are shaped now; None when nothing is new."""
        if self._own is None or self.obedience is None:
            return None
        new = self._own.read_again([text for _at, text in messages], now)
        gym = list(dict.fromkeys(name for _at, text in messages for name in self.take_gym(text, now)))
        if not new and not gym:
            return None
        out = ["I went through everything you told me once more and shaped your tasks around it.", *new]
        if gym:
            out.append(f"- Your home gym counts now: {_listed(gym)}. Exercise tasks use it.")
        out.append("- What you love comes most often, what you like now and then, and what you ruled out never.")
        if self._alone.hours.settled(self._local(now).date()):
            out.append("- A task always ends while you're still alone, with time to dress and put everything away. If somebody comes home, say so or press the button: "
                       "the task comes off, and it doesn't count against you.")
        out.append("- You don't have to keep it simple with me: write the way you talk. If I'm not sure what you mean, I ask.")          # D164
        return "\n".join([*out, *self._own.what_fits()])

    def recover(self, messages: list[tuple[datetime, str]], now: datetime) -> str | None:
        """Once: what they had mentioned before this was read. The text that tells them, or None."""
        lines = [line for at, text in messages if (line := self._hours_notice(self._user, text, now, at=at)) is not None]
        if not lines:
            return None
        out = ["You mentioned your hours earlier and I didn't keep them. I have now:", *(f"- {line[8:].split('. `schedule`')[0]}." for line in lines)]
        hours, here = self._alone.hours.get(self._local(now).date()), self._local(now)
        if self.obedience is not None and self._on("erotic_tasks") and hours is not None and here.time().replace(tzinfo=None) < hours[1]:
            out.append(f"Your daily task is on, and today's comes before {hours[1]:%H:%M}.")
        if not self._alone.hours.weekly():
            out.append(self.ask_when_alone(now))
        return "\n".join(out)
