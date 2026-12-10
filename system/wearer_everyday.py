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
from datetime import date, datetime, time, timedelta, timezone
from typing import Callable
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.decision_log import decision
from infrastructure.text import plain_text
from schedule_settings.alone import DAY_NAMES
from system.wearer_rules import rule_answer, rule_question
from system.wearer_words import gym_from_words
from system.wearer_requests import (AloneWords, alone_from_words, hours_alone, safeword, says_back, says_done, says_not_alone, switch_request, wants_a_task, wants_to_stop,
                                    work_hours_from_words)

logger = logging.getLogger("ai_coach_keyholder.system.wearer_everyday")

__all__ = ["Everyday", "ASK_WHEN_ALONE", "STOPPED", "HOURS_FIXED_AT", "ABOUT_PHOTOS"]

# Consent (D161, 2026-12-10): the invitation names the community only for spot checks. Somebody whose limit is "nothing public" must know who sees the photo of an
# erotic task before the first one, so the switch starts them only after a clear yes to this.
ABOUT_PHOTOS = ("there is one thing you have to agree to. Every task ends with a photo in Chaster, and Chaster's community votes on whether it shows the task. So other "
                "Chaster users see that photo. It shows only what the task names, never your face and nothing that identifies you or your home. Is that all right with you?")
_YES = re.compile(r"(?:(?:yes|yeah|yep|sure|ok|okay|of course|absolutely|that'?s|it'?s|that is|it is|i'm|i am|all right|alright|fine|good|agreed?|i agree|with me|by me|with that|"
                  r"sir|mistress|miss|please|thank you|thanks|no problem|completely|totally|perfectly)\b[\s,.!]*)+")
_NO = re.compile(r"(?:no|nope|rather not|i'd rather not|i would rather not|i don't want that|not all right|not ok(?:ay)?|i'm not (?:ok(?:ay)?|all right|comfortable) with (?:that|it))"
                 r"(?:[\s,.!]*(?:sir|mistress|miss|thank you|thanks|please))*[\s,.!]*")

HOURS_FIXED_AT = datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc)        # messages before this were answered by a version that kept no hours

ASK_WHEN_ALONE = ("When are you usually alone? Tell me in your own words, for example \"I'm alone on weekdays from 9 to 3\", and your tasks come only then. "
                  "Until I know, they come in your free time.")
ANSWER_WITHIN = timedelta(hours=24)
WAYS_TO_STOP = ("- One thing only: `features` shows what is on, `<feature> off` ends it (while you're locked I ask again after 24 hours first).\n"
                "- Every lock action: `halt`.\n"
                "- All of it: `leave`. Your lock then goes back to your keyholder, who is asked to unlock it for you.\n"
                "- Out of the device right now: Chaster's own emergency unlock is always yours.")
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


NO_PHOTOS_ON = "Good. Erotic tasks are on: one a day, shown in Chaster. No photo: you tell me when it's done, and I take your word for it. "
# The owner switched the photos off for them (D162): said once, at the next start.
NO_PHOTOS_NOW = ("A change to your tasks: no photos any more, and nobody votes on them. When you've done a task, say so here or mark it as done in Chaster. "
                 "I take your word for it, so be honest with me.")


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
        self.set_tasks: Callable[[bool, datetime], object] | None = None     # writes the `erotic tasks` switch after the answer about the photos
        self.photos: Callable[[], bool] = lambda: True                       # D162: False when their tasks need no photo: nothing to agree to
        self.rules: Callable[[], object] | None = None                       # `()` -> system.wearer_rules.RuleFacts
        self.release_status: Callable[[str, str, datetime], object] | None = None
        self._asked_photos = False               # the question about the photos is open; ordinary conversation closes it (the buttons stay)

    # ------------------------------------------------------------------ a safeword

    def stop_word(self, user_id: str, text: str, now: datetime) -> str | None:
        if user_id != self._user or not safeword(text):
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
        """The two buttons under that question (typed as 1 or 2 in Chaster)."""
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
        if self._asked_photos:
            first, *rest = re.split(r"(?<=[.!\n])\s*", text.strip(), maxsplit=1)
            folded = " ".join(plain_text(first).split())
            said = "votes_no" if _NO.fullmatch(folded) is not None else "votes_yes" if _YES.fullmatch(folded) is not None else None
            if said is not None:                                        # "Yes, that's fine. I'm alone on weekdays from 9 to 3."
                reply, left = self.press(user_id=user_id, row_id="photos", action=said, now=now), (rest[0].strip() if rest else "")
                more = self._handled(user_id, left, now) if left else None
                return reply if more is None else f"{reply}\n\n{getattr(more, 'text', more)}"
        reply = self._handled(user_id, text, now)
        if reply is None:
            self._asked_photos = False
        return reply

    def _handled(self, user_id: str, text: str, now: datetime):
        if says_back(text) and self.exemptions is not None and (running := self.exemptions.in_force(user_id)) is not None:
            return self.exemptions.end_early(user_id, running, now)
        if wants_to_stop(text):
            return "You can stop at any time and you don't need a reason.\n" + WAYS_TO_STOP
        switch = switch_request(text)
        if switch is not None:
            return self.command(user_id, f"{switch[0]} {switch[1]}", now)
        if wants_a_task(text):
            return self._a_task(user_id, now)
        if self.obedience is not None and not self.photos() and says_done(text) and (task := self.obedience.open_task()) is not None:
            return self.obedience.press(user_id=user_id, row_id=task["id"], action="done", now=now)
        if self.obedience is not None and says_not_alone(text) and self._alone.hours.settled(self._local(now).date()):
            off = self._company(now)
            if off is not None:
                return off
        answered = self._answer_to_the_question(text, now) or self._about_the_rules(user_id, text, now)
        if answered is not None:
            return answered
        return self._own.command(user_id, text, now) if self._own is not None else None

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

    def _a_task(self, user_id: str, now: datetime) -> str | None:
        if self.obedience is None or not self._on("erotic_tasks"):
            return self._own.about_tasks() if self._own is not None else None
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

    # ------------------------------------------------------------------ what a message mentions

    def notice(self, user_id: str, text: str, now: datetime, *, at: datetime | None = None) -> str | None:
        """One line for what was saved from this message; None when there was nothing. `at`: when they wrote it, for an older message."""
        if user_id != self._user:
            return None
        gym = self.take_gym(text, now) if self._own is not None else []
        lines = [self._hours_notice(user_id, text, now, at=at), f"(Saved: your home gym has {_listed(gym)}. Exercise tasks can use it; `gear` changes it.)" if gym else None]
        return "\n".join(line for line in lines if line) or None

    def take_gym(self, text: str, now: datetime) -> list[str]:
        """D163: the gym pieces named in a message that aren't known yet, saved; their names."""
        if self.obedience is None:
            return []
        owned = self.obedience.owned_gear()
        new = [piece for piece in gym_from_words(text) if piece not in owned]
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
                out.append(f"you're alone {_named(found, here)}, so tasks come then")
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
