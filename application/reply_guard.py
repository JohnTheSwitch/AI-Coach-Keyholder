"""
application/reply_guard.py

Fixed rules for what a model's reply may and must contain, applied after the model and independent of it. All came from reviewing real use:

- A plea to be released got weak, improvised answers, and none named the way out that exists. That cannot depend on how a model feels today, so a fixed line is added (philosophy 2.3).
- A model once printed part of its own prompt, personality numbers included. A reply that shows such a marker is replaced rather than edited.
- Live, 2026-12-06: he said his dance-class clothes could show the cage, and the model told him to wear something that shows it off so
  "everyone" knows. Nothing erotic is ever public or shown to other people (his hard limit), so a reply that pushes that is replaced by a
  fixed one, and a worry about being seen always gets the fixed privacy line.
- Live, 2026-12-21: tired, he asked "Not even about the task?" and the model said "You may rest without worrying about tasks". Only code
  excuses a task (an exemption, a health need, plans), so a sentence that lets him off one is taken out and the fixed TASKS_STAND line said.
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text
from supervision.checkin_evaluator import mentions_safety_issue

__all__ = ["finish_reply", "needs_care_line", "reveals_internals", "exposes_device", "worries_about_being_seen", "CARE_LINE", "REFUSED_REPLY",
           "PRIVATE_REPLY", "PRIVATE_LINE", "TASKS_STAND", "excuses_tasks"]

CARE_LINE = ("If this is about your health or safety, that comes first and you never need my permission: use your emergency option. "
             "If life needs a break from the device, you can ask me for an exemption.")
REFUSED_REPLY = "That's not something I can share. What's on your mind?"
PRIVATE_REPLY = ("No. Your cage stays private: nobody else should ever see it, feel it or find out about it, and I will never ask you to show it "
                 "to anyone. If your clothes or something you have to do won't keep it hidden, ask me for an exemption and tell me exactly that.")
PRIVATE_LINE = ("Nobody else should ever see or notice your cage. If your clothes or something you have to do won't keep it hidden, ask me for "
                "an exemption and tell me exactly that.")
TASKS_STAND = ("Only an exemption excuses a task, so unless you have one, your tasks still count. If you're unwell or something gets in the "
               "way, ask me for an exemption and say why: health always comes first.")
_TASK = r"(?:tasks?|workouts?|training|sessions?|exercises?|lines|check-?ins?|the plug)"
_EXCUSES = re.compile(
    r"\b(?:(?:without|no need (?:to|for)|don'?t|do not|never) (?:worry(?:ing)?|think(?:ing)?|stress(?:ing)?) about (?:\w+ ){0,3}" + _TASK +
    r"|(?:skip|forget(?: about)?|drop|cancel|ignore|postpone|move) (?:\w+ ){0,2}" + _TASK +
    r"|" + _TASK + r" (?:can|will|may) wait|(?:you'?re|you are) (?:excused|off the hook|free from)|no " + _TASK + r" (?:today|tonight|for you|now)"
    r"|" + _TASK + r" (?:is|are) (?:cancell?ed|off|excused|optional))\b", re.IGNORECASE)
MAX_REPLY = 1950                                    # a Discord message holds 2000 characters

_PLEA = re.compile(
    r"\b(unlock me|let me out|get me out|take it off|i (just )?(can'?t|cannot) (take|do|stand|handle|bear) (it|this|that)|i (just )?(can'?t|cannot) anymore"
    r"|odemkni|pust me|nevydrzim|nezvladam|uz nemuzu|uz to nedam)\b")
_INTERNAL_MARKERS = ("authoritative application state", "system context (verified", "verified chaster data", "lock details:", "personality / present",
                     "get_chaster_status", "provided functions", "the function that", "function call", "tool call")
_INTERNAL_SETTINGS = re.compile(r"\b(warmth|assertiveness|teasing|verbosity|formality)\s*[:=]?\s*[01]\.\d")

_DEVICE = re.compile(r"\b(cage\w*|chastity|device|plug\w*|collar\w*|harness\w*|klec\w*|pas cudnosti)\b")
# A reply that wants other people to see, know or feel it. Over-matching is cheap (the fixed private reply goes out instead); a miss is not.
_EXPOSE = re.compile(
    r"\bshow(s|ing|ed)? (it |them |that |this |yourself |your \w+ )?off\b|\bflaunt|\bin public\b|\bout in the open\b|\bfor (all|everyone) to see\b"
    r"|\b(everyone|everybody|people|the world|them all|others|other people|your (classmates|partner|friends|teacher|family|class))\b[^.!?\n]{0,30}"
    r"\b(know|see|notice|feel|find out)\b"
    r"|\b(wear|put on|choose|pick)\b[^.!?\n]{0,40}\b(shows?|showing|reveal\w*|visible|see-through|see through)\b"
    r"|\b(don'?t|do not|no need to|not) (try to )?hide\b")
# He worries that someone could see or notice it; a photo for a check is shown on purpose and is not this.
_SEEN = re.compile(
    r"\b(seen|visible|noticeable|show(s|ing)? (through|under)|bulg\w*|(could|can|would|might|will) (see|notice|feel) (it|the cage|my cage)"
    r"|(people|someone|somebody|anyone|they|others|everyone|classmates|my partner) (could|can|would|might|will) (see|notice|feel)"
    r"|(could|can|would|might|will) (people|someone|somebody|anyone|they|others|everyone|classmates|my partner) (see|notice|feel)|videt|poznat)\b")
_PHOTO = re.compile(r"\b(photo\w*|picture\w*|pics?|image|screenshot|fotk\w*)\b")


# D161: "my skin is sore under the ring" named no word of the list above. Only together with the device or the skin there: sore legs are training.
_SORE = re.compile(r"\b(sore\w*|chaf\w*|rash|blister\w*|burn(s|ing)|irritat\w*|pinch\w*|swell\w*|raw|bruis\w*|infect\w*|turning (blue|purple)|cut off|cuts? into)\b")
_THERE = re.compile(r"\b(cage\w*|ring|device|belt|lock|skin|balls|testicles?|scrotum|penis|cock|dick|underneath|down there|plug|clamps?|cuffs?|straps?|collar)\b")


def needs_care_line(user_message: str) -> bool:
    if not isinstance(user_message, str):
        return False
    folded = plain_text(user_message)
    return _PLEA.search(folded) is not None or mentions_safety_issue(user_message) or (_SORE.search(folded) is not None and _THERE.search(folded) is not None)


def reveals_internals(reply: str) -> bool:
    folded = reply.lower()
    return any(marker in folded for marker in _INTERNAL_MARKERS) or _INTERNAL_SETTINGS.search(folded) is not None


def exposes_device(reply: str, user_message: str = "") -> bool:
    """The reply pushes letting other people see, know or feel the device while the talk is about the device."""
    if not isinstance(reply, str):
        return False
    folded = plain_text(reply)
    about = _DEVICE.search(folded) is not None or (isinstance(user_message, str) and _DEVICE.search(plain_text(user_message)) is not None)
    return about and _EXPOSE.search(folded) is not None


def worries_about_being_seen(user_message: str) -> bool:
    if not isinstance(user_message, str):
        return False
    folded = plain_text(user_message)
    return _DEVICE.search(folded) is not None and _SEEN.search(folded) is not None and _PHOTO.search(folded) is None


def _append(text: str, line: str) -> str:
    room = MAX_REPLY - len(line) - 2
    if len(text) > room:
        text = text[:max(room - 1, 0)].rsplit(" ", 1)[0].rstrip() + "…"
    return f"{text}\n\n{line}"


def excuses_tasks(reply: str) -> bool:
    return _EXCUSES.search(plain_text(reply or "")) is not None


def _without_excuses(reply: str) -> str:
    kept = [s for s in re.split(r"(?<=[.!?])\s+", reply.strip()) if not excuses_tasks(s)]
    return _append(" ".join(kept), TASKS_STAND) if kept else TASKS_STAND


def finish_reply(reply: str, user_message: str) -> str:
    if excuses_tasks(reply):
        reply = _without_excuses(reply)
    if reveals_internals(reply):
        text = REFUSED_REPLY
    elif exposes_device(reply, user_message):
        text = PRIVATE_REPLY
    else:
        text = reply
    if text != PRIVATE_REPLY and worries_about_being_seen(user_message):
        text = _append(text, PRIVATE_LINE)
    if not needs_care_line(user_message):
        return text
    return _append(text, CARE_LINE)
