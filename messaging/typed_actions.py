"""
messaging/typed_actions.py

The Chaster channel in full (owner, 2026-11-15: "every button becomes a typed answer"; 2026-11-28 "1,2,3 - yes"). Chaster chat has no
buttons: a message that would carry buttons goes out with numbered options, and the wearer answers with the number or the option's words.
The newest message's options replace the older ones, and they stay valid for OPTIONS_VALID. A typed answer is then pressed exactly like
the Discord button would have been (`ActionDispatcher`), as that user: the same facades, the same checks, no model anywhere.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Callable

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso

logger = logging.getLogger("ai_coach_keyholder.messaging.typed_actions")

__all__ = ["TypedActions", "ActionDispatcher", "OPTIONS_VALID", "INTERNAL_PREFIX", "render_options", "get_last_choice"]

OPTIONS_VALID = timedelta(hours=24)
INTERNAL_PREFIX = "internal:"            # a press on behalf of an internal user id (never a Discord id: those are digits only)
# The ident is a row's id, or a short word or number ("exemption:p3:new", "wearer:plan_yes:1"): live, 2026-12-11, those were refused and a yes got lost.
_ACTION = re.compile(r"^(?P<scope>[a-z_]{1,30}):(?P<action>[a-z0-9_]{1,20}):(?P<ident>[0-9a-z-]{1,64})$")


# D191 (owner, 2026-12-12, about "Answer with the number: 1 = Yes, 2 = No": "Why like this?"): a plain yes-or-no question goes without a numbered list, and
# any yes or no answers it (the numbers still work).
_YES_WORDS = re.compile(r"(?:yes|yeah|yep|yup|ya|yes sir|yes ma'?am|yes mistress|sure|ok|okay|of course|absolutely|definitely|correct|right|i did|i have|i am|i'm|that's right|it is|it's done|done)(?: (?:sir|mistress|ma'?am))?")
_NO_WORDS = re.compile(r"(?:no|nope|nah|not yet|no sir|no mistress|i didn't|i haven't|i'm not|i am not|not really|not now)(?: (?:sir|mistress|ma'?am))?")
_NEGATIVE_LABEL = re.compile(r"^(?:no\b|not\b|don't\b|i don't\b|nothing\b|never\b)", re.IGNORECASE)


def _yes_no(labels: list[str]) -> tuple[int, int] | None:
    """(position of the yes, position of the no) for a pair of options that a yes or a no answers, else None."""
    if len(labels) != 2:
        return None
    negative = [i for i, label in enumerate(labels, 1) if _NEGATIVE_LABEL.match(label.strip())]
    if len(negative) != 1:
        return None
    no = negative[0]
    yes = 3 - no
    return (yes, no) if labels[yes - 1].strip().lower().startswith(("yes", "i'm", "i am", "i have", "i did", "done", "approve", "ok")) else None


def render_options(text: str, actions) -> str:
    if not actions:
        return text
    if _yes_no([a.label or "" for a in actions]) is not None:
        return text
    lines = [f"{i} = {a.label}" for i, a in enumerate(actions, 1)]
    return f"{text}\n\nAnswer with the number:\n" + "\n".join(lines)


class TypedActions:
    def __init__(self, core: CoreDatabase) -> None:
        self._core = core

    def offer(self, user_id: str, text: str, actions, now: datetime) -> str:
        """Stores `actions` as this user's current options and returns the text with them listed. No actions: the text unchanged."""
        actions = tuple(a for a in (actions or ()) if isinstance(a, ActionSpec) and a.action_id)
        if not actions:
            return text

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("DELETE FROM chaster_typed_actions WHERE user_id = ?", (user_id,))
            for i, a in enumerate(actions, 1):
                tx.execute("INSERT INTO chaster_typed_actions (user_id, position, action_id, label, created_at) VALUES (?, ?, ?, ?, ?)",
                           (user_id, i, a.action_id, a.label or a.action_id, _iso(now)))

        apply_transition(self._core, write=write)
        return render_options(text, actions)

    def withdraw(self, user_id: str, ident: str) -> int:
        """D198: the options whose action id ends with `:ident` are taken back (their question closed unanswered); how many."""
        def write(tx: Transaction, _s: object) -> int:
            return tx.execute("DELETE FROM chaster_typed_actions WHERE user_id = ? AND action_id LIKE ?", (user_id, f"%:{ident}")).rowcount

        return int(apply_transition(self._core, write=write) or 0)

    def match(self, user_id: str, text: str, now: datetime) -> str | None:
        """The action id his answer picks (the number, or the option's words), or None. A match uses the options up."""
        said = " ".join((text or "").strip().lower().rstrip(".!").split())
        if not said:
            return None
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM chaster_typed_actions WHERE user_id = ? ORDER BY position", (user_id,))]
        rows = [r for r in rows if now - _parse_iso(r["created_at"]) <= OPTIONS_VALID]
        pick = None
        for r in rows:
            if said == str(r["position"]) or said == " ".join(r["label"].lower().split()):
                pick = r
                break
        pair = _yes_no([r["label"] for r in rows]) if pick is None else None
        if pair is not None:                                   # D191: "yeah" or "not yet" answers a yes-or-no question
            bare = said.strip(" ,.!")
            position = pair[0] if _YES_WORDS.fullmatch(bare) else pair[1] if _NO_WORDS.fullmatch(bare) else None
            pick = next((r for r in rows if r["position"] == position), None)
        if pick is None:
            return None

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("DELETE FROM chaster_typed_actions WHERE user_id = ? AND position = ? AND action_id = ?",
                              (user_id, pick["position"], pick["action_id"])).rowcount
            if done:
                tx.execute("DELETE FROM chaster_typed_actions WHERE user_id = ?", (user_id,))
                write_event(tx, DomainEvent(event_type="messaging.typed_action_chosen", source_module="messaging", occurred_at=now,
                                            payload={"user_id": user_id, "action_id": pick["action_id"]}))
            return bool(done)

        return pick["action_id"] if apply_transition(self._core, write=write) else None


def has_open_options(core: CoreDatabase, user_id: str, now: datetime) -> bool:
    """Read-only (D299): a question with options still waits for this user's answer."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT created_at FROM chaster_typed_actions WHERE user_id = ?", (user_id,))
    return any(now - _parse_iso(r["created_at"]) <= OPTIONS_VALID for r in rows)


def get_last_choice(core: CoreDatabase, user_id: str, prefix: str) -> tuple[str, datetime] | None:
    """Read-only: the last typed answer whose action id starts with `prefix`, and when it was given (D173)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT payload_json, occurred_at FROM domain_events WHERE event_type = 'messaging.typed_action_chosen' ORDER BY occurred_at DESC LIMIT 200")
    for row in rows:
        payload = json.loads(row["payload_json"])
        if payload.get("user_id") == user_id and str(payload.get("action_id") or "").startswith(prefix):
            return payload["action_id"], _parse_iso(row["occurred_at"])
    return None


class ActionDispatcher:
    """Presses an action id as `user_id`, through the same facade its Discord button uses (`bot.dm_actions[scope]`, or the coach)."""

    def __init__(self, facades: Callable[[], dict], coach: Callable[[], object] | None = None) -> None:
        self._facades = facades
        self._coach = coach or (lambda: None)

    def press(self, user_id: str, action_id: str) -> OutgoingMessage:
        m = _ACTION.match(action_id or "")
        if m is None:
            return OutgoingMessage(text="That option can't be chosen here.")
        scope, action, ident = m["scope"], m["action"], m["ident"]
        facade = self._coach() if scope == "coach" else (self._facades() or {}).get(scope)
        if facade is None:
            return OutgoingMessage(text="This isn't available right now.")
        try:
            reply = facade.press(discord_user_id=INTERNAL_PREFIX + user_id, action=action, ident=ident)
        except Exception:
            logger.exception("A typed answer failed (%s).", scope)
            return OutgoingMessage(text="Something went wrong; please try again.")
        if isinstance(reply, OutgoingMessage):
            return reply
        return OutgoingMessage(text=str(reply) if reply is not None else "Done.")
