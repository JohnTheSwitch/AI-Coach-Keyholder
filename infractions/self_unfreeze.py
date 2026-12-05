"""
infractions/self_unfreeze.py

SelfUnfreezeWatch (owner, 2026-12-05, single-account mode: "An unfreeze the bot didn't do is treated as tampering, an incident like the other
detectors"). With his own account as the only one, his lock's permissions must let him freeze and unfreeze, so the Chaster app shows him the
unfreeze button too. Each pass reads the lock's own Chaster history (`POST /locks/{id}/history`, read-only, provider-reported) and takes every
`lock_unfrozen` entry that:

  - came after the bot itself had frozen the lock (the latest bot action before it was a freeze: the barrier was the bot's), and
  - has no unfreeze by the bot within MATCH of it (the bot acts through the same account, so only the time tells them apart), and
  - is not marked as done by a keyholder, an extension or the system (an entry with no role, or the wearer's, counts).

Each such entry raises one SELF_UNFREEZE signal (rule group SYSTEM_TAMPERING), once per history entry. Like every detector finding he is
asked first; a health or safety need clears it, and an approved exemption or vacation over that time excuses it. Nothing here writes to Chaster.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from infractions.signals import InfractionSignals, SignalKind

logger = logging.getLogger("ai_coach_keyholder.infractions.self_unfreeze")

__all__ = ["SelfUnfreezeWatch", "MATCH", "LOOK_BACK", "self_unfreezes", "entry_time"]

MATCH = timedelta(minutes=5)          # a bot unfreeze this close to the entry is the bot's own
LOOK_BACK = timedelta(days=366)       # how far back the bot's own actions are read (a lock frozen for weeks still counts as the bot's)
_NOT_HIS = frozenset({"keyholder", "extension", "system", "admin", "bot"})

DETAIL = "The lock was unfrozen in Chaster, and the bot did not unfreeze it."
WEARER_TEXT = ("Your lock was unfrozen in Chaster at {time}, and I did not do it. In single-account mode the unfreeze is mine to give. "
               "What happened?")


def entry_time(entry: dict) -> datetime | None:
    value = entry.get("createdAt")
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_iso(value)
    except (TypeError, ValueError):
        return None


def self_unfreezes(history: list, bot_actions: list[tuple[datetime, str]]) -> list[tuple[str, datetime]]:
    """Pure: (entry id, time) of each unfreeze in `history` that the bot did not do while its barrier was up (see the module docstring)."""
    out = []
    for entry in history or []:
        if not isinstance(entry, dict) or entry.get("type") != "lock_unfrozen":
            continue
        role = entry.get("role")
        if isinstance(role, str) and role.lower() in _NOT_HIS:
            continue
        at = entry_time(entry)
        if at is None:
            continue
        prior = [(t, action) for t, action in bot_actions if t <= at]
        if not prior or max(prior)[1] != "freeze":
            continue                                       # the bot never froze it, or had unfrozen it itself: not its barrier then
        if any(action == "unfreeze" and abs((t - at).total_seconds()) <= MATCH.total_seconds() for t, action in bot_actions):
            continue                                       # the bot's own unfreeze
        entry_id = entry.get("_id") if isinstance(entry.get("_id"), str) and entry.get("_id") else _iso(at)
        out.append((entry_id, at))
    return out


class SelfUnfreezeWatch:
    def __init__(self, *, user_id: str, trust_domain: str, signals: InfractionSignals,
                 lock_of: Callable[[datetime], str | None], read_history: Callable[[str, datetime], list],
                 bot_actions: Callable[[datetime], list[tuple[datetime, str]]]) -> None:
        self._user, self._domain, self._signals = user_id, trust_domain, signals
        self._lock_of, self._read_history, self._bot_actions = lock_of, read_history, bot_actions

    def poll(self, now: datetime) -> list[str]:
        lock_id = self._lock_of(now)
        if not lock_id:
            return []
        try:
            history = self._read_history(lock_id, now)
        except Exception as exc:
            logger.warning("The self-unfreeze watch could not read the lock history (%s).", type(exc).__name__)
            return ["self-unfreeze: history unreadable"]
        actions = self._bot_actions(now - LOOK_BACK)
        raised = 0
        for entry_id, at in self_unfreezes(history, actions):
            raised += self._signals.raise_signal(
                user_id=self._user, kind=SignalKind.SELF_UNFREEZE, subject_id=f"{lock_id}:{entry_id}", trust_domain=self._domain, now=now,
                detail=DETAIL, wearer_text=WEARER_TEXT.format(time=f"{at:%Y-%m-%d %H:%M} UTC"),
                facts=f"Chaster's history of lock {lock_id}: lock_unfrozen at {_iso(at)}; no unfreeze by the bot within {int(MATCH.total_seconds() // 60)} "
                      "minutes, and the bot's last action before it was a freeze.",
                window=(at - MATCH, at + MATCH))
        if raised:
            logger.info("Self-unfreeze watch: %d unfreeze(s) the bot did not do.", raised)
        return []
