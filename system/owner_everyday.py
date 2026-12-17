"""
system/owner_everyday.py

D178 (owner, 2026-12-11: "Make sure that the things are available for all the users and that what you think I would be interested in is turned on for me"): the ordinary
words other wearers have (system/wearer_everyday.py, D161-D175), for the owner. On for him: a safeword, features and tasks asked for in a sentence, "I'm back", his sets in a
sentence, how an exercise is done, a workout on a day that went wrong, a reason given without pressing Explain, the seal check, and the question "is that what you mean?".

Different for him, because his own rules say so: pain is asked about with one button instead of ending the session at once (sore legs after a leg day are not an injury), his
task photos stay, and the hours he is alone are never taken from a sentence (they would change when his tasks can come).
"""

from __future__ import annotations

import re

import logging
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.decision_log import decision
from system.seal_check import wants_seal_check
from system.wearer_everyday import UNWELL, Everyday
from system.wearer_requests import safeword, says_back, says_no_time, says_unwell, switch_request, wants_a_task
from training.how_to import asks_how, how_to
from training.service import named_exercises

logger = logging.getLogger("ai_coach_keyholder.system.owner_everyday")

__all__ = ["OwnerEveryday", "STOPPED"]

STOPPED = ("Stopped. Today's task is off, and this never counts against you. If something hurts or feels wrong, take it off or out now.\n"
           "To get out of the device: ask me for a health exemption, or use Chaster's own emergency unlock; you never need my permission for that. "
           "Tell me what happened when you want to, not before.")
# D223 (owner, 2026-12-17: "I want to give you more control over this project and me but for that we would need to establish a safeword";
# "purple onions/purple onion as a safeword"): his own safeword. It stops everything as "red" does, and it puts Claude's control on hold: the
# decision log line below is what Claude's reviews look for, and until he and Claude have talked Claude changes nothing about him.
_PURPLE_ONION = re.compile(r"(?:\bpurple[\s-]*onions?\b[\s,.!]*)+")
CLAUDE_HOLD = "Claude is told too: nothing new from Claude until the two of you have talked."


def purple_onion(text: str) -> bool:
    said = " ".join((text or "").lower().split())
    return len(said) <= 80 and _PURPLE_ONION.search(said) is not None


REST = "That comes first. Shall I take today's workout off? A health need never counts against you."


class OwnerEveryday(Everyday):
    def __init__(self, *, user_id, features, feature_on, local) -> None:
        super().__init__(user_id=user_id, features=features, feature_on=feature_on, own=None, schedule=None, local=local,
                         alone=SimpleNamespace(hours=SimpleNamespace(settled=lambda day: False)))
        self._rest: str | None = None                                        # the card that asks whether today's workout comes off

    def _is_safeword(self, text: str) -> bool:
        return safeword(text) or purple_onion(text)

    def stop_word(self, user_id: str, text: str, now: datetime) -> str | None:
        if user_id != self._user or not self._is_safeword(text):
            return None
        toy = getattr(self.obedience, "toy", None)
        try:
            if toy is not None:
                toy.stop()                                                   # first of all: whatever is running stops
        except Exception:
            logger.exception("The toy could not be stopped after a safeword; the task still ends.")
        super().stop_word(user_id, text, now)
        decision("claude", "SAFEWORD: the owner used his safeword; Claude's control is on hold until they have talked (D223).")
        return STOPPED + "\n" + CLAUDE_HOLD

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime):
        if user_id == self._user and action in ("rest_yes", "rest_no"):
            asked, self._rest = self._rest, None
            if asked != row_id:
                return "That question is closed. Just tell me again."
            if action == "rest_no":
                return "Good. Take it easy, and stop if it gets worse."
            return UNWELL if self.obedience.rest_today(now) else "Today's workout is already decided."
        return super().press(user_id=user_id, row_id=row_id, action=action, now=now)

    def notice(self, user_id: str, text: str, now: datetime, *, at: datetime | None = None):
        return self.gear.notice(user_id, text, now) if self.gear is not None else None

    def _handled(self, user_id: str, text: str, now: datetime):
        if says_back(text) and self.exemptions is not None and (running := self.exemptions.in_force(user_id)) is not None:
            return self.exemptions.end_early(user_id, running, now)
        if self.seal is not None and wants_seal_check(text):
            return self.seal.start(now)
        switch = switch_request(text)
        if switch is not None:
            return self.command(user_id, f"{switch[0]} {switch[1]}", now)
        if wants_a_task(text):
            return self._a_task(user_id, now)
        if (sets := self._sets(user_id, text, now)) is not None:
            return sets
        if (how := self._how(text)) is not None:
            return how
        if self.obedience is not None and self._on("workouts"):
            if says_unwell(text) and self.obedience.can_rest(now):
                self._rest = str(uuid4())
                return OutgoingMessage(text=REST, actions=(ActionSpec(action_id=f"wearer:rest_yes:{self._rest}", label="Yes, take it off", style="primary"),
                                                           ActionSpec(action_id=f"wearer:rest_no:{self._rest}", label="No, I'll do it")))
            if says_no_time(text) and (offer := self.obedience.move_offer(now)) is not None:
                return offer
        return self._is_that_why(text)

    def _a_task(self, user_id: str, now: datetime) -> str | None:
        if self.obedience is None or not self._on("erotic_tasks"):
            return None
        today = self.obedience.task_now(now)
        if today.startswith(("You've had", "There's no task")):
            return self.obedience.extra_task_command(user_id, "extra task", now)
        return today

    def _how(self, text: str) -> str | None:
        plan = getattr(getattr(self.obedience, "training", None), "plan", None)
        if plan is None or not asks_how(text):
            return None
        said = [f"{plan.exercises[key].name}: {how}" for key in named_exercises(plan, text) if (how := how_to(plan.exercises[key].name)) is not None]
        return "\n".join(said) if said else None


def wire_owner(application_service, obedience, *, features, gear, exemptions, signals, seal, meaning, local) -> OwnerEveryday:
    """The owner's ordinary words, over the commands, tasks and findings he already has."""
    user = obedience.user_id
    commands = application_service.features_command
    day = OwnerEveryday(user_id=user, features=commands, feature_on=lambda f: features.is_on(user, f), local=local)
    day.obedience, day.gear, day.exemptions, day.signals, day.seal, day.meaning = obedience, gear, exemptions, signals, seal, meaning
    application_service.stop_word, application_service.everyday, application_service.noticed = day.stop_word, day.answer, day.notice
    application_service.seal_check = seal
    decision("settings", "The owner's ordinary words are on (D178).")
    return day
