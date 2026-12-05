"""
infractions/self_extension_edit.py

SelfExtensionEditWatch (owner, 2026-12-05, single-account mode: "When it is a self lock, the system has to be able to change the extensions
how it needs"; an extension change the bot did not make: "Finding + put back"). For the bot to edit the extensions of his self-lock, the
lock's permissions must let the WEARER edit them, so the Chaster app lets him change them too. Each pass reads the lock's own Chaster history
(read-only, provider-reported; `extension_enabled` and `extension_updated` verified there, chaster_capability_map.md) and takes every
extension entry that:

  - came after the bot first saw the lock (the release engine's first-seen time; setting a new lock up is his), and
  - has no extension edit by the bot just before it (the bot journals each edit before sending it, chaster_execution/extension_journal.py:
    an entry from MATCH after a bot edit down to SKEW before it is the bot's own), and
  - is not marked as done by a keyholder, an extension or the system.

Each such entry raises one SELF_EXTENSION_EDIT signal (rule group SYSTEM_TAMPERING), once per history entry; like every detector finding he is
asked first. "Put back" is the extension guard's job (chaster_execution/extension_guard.py): it restores what the coach enforces on its own
pass. Nothing here writes to Chaster.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from infrastructure.time_format import iso as _iso
from infractions.self_unfreeze import LOOK_BACK, entry_time
from infractions.signals import InfractionSignals, SignalKind

logger = logging.getLogger("ai_coach_keyholder.infractions.self_extension_edit")

__all__ = ["SelfExtensionEditWatch", "self_extension_edits", "EDIT_TYPES", "MATCH", "SKEW"]

EDIT_TYPES = frozenset({"extension_enabled", "extension_updated", "extension_disabled"})
MATCH = timedelta(minutes=5)           # Chaster logs the bot's edit at most this long after the bot journaled it
SKEW = timedelta(minutes=1)            # the two clocks may differ this much the other way
_NOT_HIS = frozenset({"keyholder", "extension", "system", "admin", "bot"})

DETAIL = "An extension of the lock was changed in Chaster, and the bot did not change it."
WEARER_TEXT = ("An extension on your lock was changed in Chaster at {time}, and I did not do it. In single-account mode the extensions are "
               "mine to set. What happened?")


def self_extension_edits(history: list, first_seen: datetime | None, bot_writes: list[datetime]) -> list[tuple[str, datetime, str]]:
    """Pure: (entry id, time, entry type) of each extension edit in `history` that the bot did not make (see the module docstring).
    `first_seen` None (the bot never saw this lock): nothing counts."""
    out = []
    for entry in history or []:
        if not isinstance(entry, dict) or entry.get("type") not in EDIT_TYPES:
            continue
        role = entry.get("role")
        if isinstance(role, str) and role.lower() in _NOT_HIS:
            continue
        at = entry_time(entry)
        if at is None or first_seen is None or at < first_seen:
            continue                                       # before the bot ran this lock (setting it up is his)
        if any(t - SKEW <= at <= t + MATCH for t in bot_writes):
            continue                                       # the bot's own edit
        entry_id = entry.get("_id") if isinstance(entry.get("_id"), str) and entry.get("_id") else _iso(at)
        out.append((entry_id, at, entry["type"]))
    return out


class SelfExtensionEditWatch:
    def __init__(self, *, user_id: str, trust_domain: str, signals: InfractionSignals,
                 lock_of: Callable[[datetime], str | None], read_history: Callable[[str, datetime], list],
                 first_seen: Callable[[str], datetime | None], bot_writes: Callable[[datetime], list[datetime]]) -> None:
        self._user, self._domain, self._signals = user_id, trust_domain, signals
        self._lock_of, self._read_history = lock_of, read_history
        self._first_seen, self._bot_writes = first_seen, bot_writes

    def poll(self, now: datetime) -> list[str]:
        lock_id = self._lock_of(now)
        if not lock_id:
            return []
        try:
            history = self._read_history(lock_id, now)
        except Exception as exc:
            logger.warning("The self-edit watch could not read the lock history (%s).", type(exc).__name__)
            return ["self-extension-edit: history unreadable"]
        raised = 0
        for entry_id, at, kind in self_extension_edits(history, self._first_seen(lock_id), self._bot_writes(now - LOOK_BACK)):
            raised += self._signals.raise_signal(
                user_id=self._user, kind=SignalKind.SELF_EXTENSION_EDIT, subject_id=f"{lock_id}:{entry_id}", trust_domain=self._domain, now=now,
                detail=DETAIL, wearer_text=WEARER_TEXT.format(time=f"{at:%Y-%m-%d %H:%M} UTC"),
                facts=f"Chaster's history of lock {lock_id}: {kind} at {_iso(at)}; the bot sent no extension edit from "
                      f"{int(MATCH.total_seconds() // 60)} minutes before it, and the bot had already seen this lock.",
                window=(at - MATCH, at + MATCH))
        if raised:
            logger.info("Self-edit watch: %d extension change(s) the bot did not make.", raised)
        return []
