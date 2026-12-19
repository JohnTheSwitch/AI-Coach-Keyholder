"""
application/natural_queries.py

Zero-Command UX: natural questions for the read-only commands. A question maps to the same handler as the old phrase, so the answer comes from real records and
never from a model. Only whole questions match (with Czech variants), so a sentence that merely mentions a task stays conversation.

READ-ONLY by construction: everything that changes something keeps an exact phrase or a button, because those must never be guessed (phase_j_proposal.md 3.3).
A test pins that every target here is a read-only command.
"""

from __future__ import annotations

import re

from infrastructure.text import plain_text

__all__ = ["asks_which_incident", "read_only_command", "READ_ONLY_TARGETS", "CAPABILITIES_TEXT", "COMMANDS_TEXT"]

CAPABILITIES_TEXT = (
    "I'm your coach and keyholder, and you can just talk to me.\n\n"
    "Ask me things like \"what's my task?\", \"am I on vacation?\", \"how am I doing?\" or \"what's my lock status?\", or tell me how your day went. "
    "If life needs a break from the device, just say you need an exemption.\n\n"
    "Anything that changes something, I'll confirm with a button or an exact phrase first. Health and safety always come first, and they never need my permission."
)

# Owner, 2026-11-16: "these commands are piling up. Can you do a help command?" `help` now also lists what he can type, grouped; `help all`
# lists every command. Only commands that are wired in this bot are named (a line about a feature that is off says nothing harmful).
COMMANDS_TEXT = (
    "**Things you can type**\n\n"
    "**Your lock**\n"
    "- \"What is holding my release?\" or \"Am I under supervision?\": what holds it, and about when it ends\n"
    "- `chaster status`: your lock as Chaster reports it\n\n"
    "**Training**\n"
    "- `log squat 105 4x9` or `log pullups 8,8,7`: record your sets (the weight goes up when every set hits the top); different weights "
    "`log bench 75x5 75x4 60x10`, added weight `log pullups +15 7,6,5`, any other exercise `log dips 10,8`, one exercise per line\n"
    "- `extra training`: one more short session today (once a week)\n\n"
    "**Tasks**\n"
    "- `extra task` or `extra task at 21:00`: one more erotic task today (once a day; counts like any task)\n\n"
    "**Your gear**\n"
    "- Just mention it (\"I have a collar\", \"my blindfold broke\") and I ask whether to change your list\n"
    "- `gear`: what you own; `gear add <piece>` and `gear remove <piece>` work too (while locked a removal waits 24 h)\n\n"
    "**Switches**\n"
    "- `features`: what is on and off for you\n"
    "- `<feature> off` / `<feature> on` (while locked, off waits 24 h)\n\n"
    "**Other**\n"
    "- `vacation`, `photo check-ins on|off`, `weekly review on|off`, `persona`, `memory`, `forget all`, `channel discord|chaster`, `mode`\n"
    "- Need a break from the device? Just say you need an exemption. Health and safety never need my permission.\n\n"
    "`help all` lists every command."
)

_QUESTIONS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (command, re.compile(pattern)) for command, pattern in (
        ("help", r"what can you do|how do you work|what can i ask( you)?|what can i do here|co umis|co vsechno umis"),
        ("task active", r"(whats|what is|what are) (my|the|todays|today s)( current| active| obedience| daily)? tasks?( for)?( today)?"
                        r"|do i have (a|any) tasks?( today)?|show( me)? my tasks?( today)?|what do i have to do today|jaky mam ukol|mam nejaky ukol"
                        r"|jaky je (dnesni )?ukol( dnes)?"),
        ("vacation", r"am i on( a)? vacation|do i have a vacation( planned)?|is my vacation (on|running)|mam dovolenou"),
        ("status", r"how long is left on my penalty( window)?|how long is my penalty( window)?|is there a penalty window|am i in a penalty window"
                   r"|do i have a penalty( window)?|whats my penalty( window)?( status)?"
                   # D192 (live, 2026-12-12: a question about when the Penalty Window ends got the lock's status)
                   r"|how long (till|until|to|before) (the )?(end of )?(my |the )?penalty( window)?( ends?| is over)?"
                   # D241 (live, 2026-12-19: "How much time till the penalty window ends?" reached the model, which said it didn't know)
                   r"|how (much time|many hours|many days)( is)?( left)? (till|until|to|before) (the )?(end of )?(my |the )?penalty( window)?( ends?| is over)?"
                   r"|when (does|will) (my |the )?penalty( window)? (end|be over|finish|stop)|when is (my |the )?penalty( window)? over"
                   r"|how (much|many hours?)( time| longer)?( is)?( left)? (on|in|of) (my |the )?penalty( window)?"
                   r"|how long (is )?(left|remaining)( on| in| of)? (my |the )?penalty( window)?|how long (is )?(the|my) penalty( window)?"),
        ("memory", r"what do you (remember|know) about me|show( me)? (my|your) memory"),
        ("telemetry", r"what (do you|are you) (record|recording|track|tracking)( about me)?"),
        ("mode", r"what mode am i in|which mode am i in|whats my mode"),
        ("lock status", r"what did i report|whats my lock report"),
        ("channel status", r"where do you (send|message) (me|your messages)|which channel do you use"),
        ("preferences", r"what are my preferences|show( me)? my preferences"),
    )
)
READ_ONLY_TARGETS = frozenset(command for command, _ in _QUESTIONS)

_EDGES = re.compile(r"^[\s,.!?]+|[\s,.!?]+$")


_INCIDENT = re.compile(r"(?:(?:sorry|sir|wait|ok|okay|but|huh|and|hey)[\s,]+)*(?:what|which|whats|what was|what is|what was the|what is the|whats the|whats this|what was this|what kind of|what confirmed|which confirmed"
                       r"|tell me about the|explain the|show(?: me)?(?: my| the)?)(?: (?:confirmed|last|latest|recent))? (?:incidents?|rule problem|violations?)"
                       r"(?: (?:was|is) (?:it|that|this)| did i (?:do|have|get)| do you mean| are you talking about| counted(?: against me)?| yesterday| on \w+day| (?:was )?confirmed)*"
                       r"|what counted against me|what did i do wrong(?: yesterday| on \w+day)?|my incidents|why did (?:yesterday|\w+day) (?:earn nothing|cost me time)")


def asks_which_incident(message: str) -> bool:
    """D175: "What incident?", "What did I do wrong?". Whole messages only."""
    if not isinstance(message, str) or len(message) > 120:
        return False
    text = re.sub(r"\s+", " ", _EDGES.sub("", plain_text(message).replace("'", "")))
    return _INCIDENT.fullmatch(text) is not None


def read_only_command(message: str) -> str | None:
    """The read-only command this whole message asks for, or None."""
    if not isinstance(message, str) or len(message) > 120:
        return None
    text = _EDGES.sub("", plain_text(message).replace("'", ""))
    text = re.sub(r"\s+", " ", text)
    for command, pattern in _QUESTIONS:
        if pattern.fullmatch(text):
            return command
    return None
