"""
system/wearer_intent.py

D164 (a wearer's feedback, 2026-12-10: they "had to keep the request as simple as possible" before the bot understood it): what a message asks for when none of the
readers in `system/wearer_requests.py` knows its wording. The local model only names one label; code asks the wearer whether that is what they meant, and only their yes
does anything (system/wearer_everyday.py). An unknown answer, a failure or NONE means: an ordinary message.

`may_be_a_request` keeps small talk away from this extra model call.
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text

__all__ = ["intent_reader", "PROMPT", "LABELS", "read_label", "may_be_a_request"]

LABELS = ("TASKS_ON", "TASKS_OFF", "WORKOUTS_ON", "WORKOUTS_OFF", "WANT_TASK", "TASK_DONE", "CANT_NOW", "TASK_DISLIKED", "LET_OUT", "NONE")
PROMPT = """You label ONE chat message. The writer wears a locked chastity cage by their own choice and writes to an app that is their keyholder. The app can give them erotic tasks at home, \
one a day, and workouts. Answer with exactly one label and nothing else:

TASKS_ON - they want the daily erotic tasks to begin
TASKS_OFF - they want the erotic tasks to stop or pause
WORKOUTS_ON - they want the app to give them workouts or a training plan
WORKOUTS_OFF - they want the workouts to stop or pause
WANT_TASK - they want something to do right now
TASK_DONE - they report that they have just done the task the app gave them
CANT_NOW - they cannot do the task now because somebody is there
TASK_DISLIKED - they never want to get a certain task again
LET_OUT - they ask for the cage to come off or for time without it
NONE - anything else

NONE covers feelings, thanks, greetings, plans, questions about how tasks work, tasks at work or chores of their own, a task they have not done yet, and what happened on \
another day. If you are not sure, answer NONE.

Examples:
"My boss gave me three tasks today" -> NONE
"I'll start the task soon" -> NONE
"Thanks, the workout plan is great" -> NONE
"I went running this morning" -> NONE
"Yesterday's task was great" -> NONE
"What are the tasks like?" -> NONE
"I'm ready whenever you want to begin with the naughty assignments" -> TASKS_ON
"I did everything exactly as you said, Sir" -> TASK_DONE
"Not a good moment, my sister is visiting" -> CANT_NOW
"Could I have one evening without the cage?" -> LET_OUT"""

_HINT = re.compile(r"\b(?:tasks?|assignments?|workouts?|train(?:ing)?|exercise|erotic|naughty|kinky|order(?:ed|s)?|told me|you (?:said|asked|want(?:ed)?)|something (?:to do|for me)|what (?:should|can|do) i do|next|"
                   r"bored|done|finished|completed|wrapped|did (?:it|that|everything)|for the whole|right now|can't (?:do|now|right)|cannot do|not now|bad time|bad timing|is here|are here|next room|visiting|never (?:send|give)|"
                   r"again|any ?more|not for me|wasn't for me|without (?:it|this|the)|take (?:it|this) off|off for|get(?:ting)? (?:it|this) off|out of (?:it|this)|unlock\w*|release\w*|pause|stop|start|begin)\b")


def may_be_a_request(text: str) -> bool:
    return isinstance(text, str) and 8 <= len(text.strip()) <= 300 and _HINT.search(plain_text(text)) is not None


def intent_reader(model):
    """text -> a label, by the local model; None without a model."""
    if model is None:
        return None
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole

    def meaning(text: str) -> str | None:
        return read_label(model.generate(request=ModelGenerationRequest(
            messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=PROMPT), ModelMessage(role=ModelMessageRole.USER, content=text)),
            max_output_characters=60, deterministic=True)))

    return meaning


def read_label(answer: str | None) -> str | None:
    """The one label in the model's answer; None for NONE, for several and for anything else."""
    found = {label for label in LABELS if re.search(rf"\b{label}\b", (answer or "").upper())}
    return found.pop() if len(found) == 1 and found != {"NONE"} else None
