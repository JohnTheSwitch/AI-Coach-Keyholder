"""
infractions/keyholder_action.py

KeyholderActionWatch (D139, owner 2026-12-07: "I don't like that the window is open. It's a way to do something unauthorized to my lock";
chose "Detect + hide window"). The keyholder account (AI_Coach_Keyholder) is the bot's, but it stays signed in to chaster.app on his PC
(windows/keyholder_browser.ps1, D120) so Chaster never calls it inactive, and he knows its login anyway. Anything done to his lock AS THE
KEYHOLDER that the bot did not do is therefore treated as tampering. Two-account mode only (in single-account mode there is no keyholder
account; the self-unfreeze and self-edit watches cover it).

Each pass reads the lock's own Chaster history (`POST /locks/{id}/history`, read-only, provider-reported) and takes every entry marked as
done by the keyholder (`role` "keyholder") from WATCH_FROM on (and after the bot first saw the lock, when known) that:

  - `lock_unfrozen`: has no freeze/unfreeze call of the bot's within MATCH (the executor, the penalty barrier, the operator's manual ones);
  - `time_changed`: has no timer-to-0 call of the bot's within MATCH (the bot never adds time, so any other change is not its own);
  - `temporary_opening_opened`: has no exemption opening of the bot's from SKEW before it to MATCH after it;
  - `extension_enabled` / `extension_updated` / `extension_disabled`: has no journaled extension edit of the bot's in that window;
  - any type naming an unlock, a deletion, an archive, resigning, converting to a self-lock, trust, the deserted-combination policy, a limit,
    the settings, the timer or the combination: the bot never does these.

Other keyholder entries (assigned tasks, verification pictures, freezes) are the bot's ordinary work or only tighten the lock. Each such entry
raises one KEYHOLDER_ACTION signal (rule group SYSTEM_TAMPERING), once per history entry; like every detector finding he is asked first, a
health or safety need clears it and an approved exemption or vacation over that time excuses it. Nothing here writes to Chaster.

D144 (owner, 2026-12-08: "I approve: Two incidents for one act"; live, 07:21-07:22: an extension changed, then an opening, 8 seconds apart):
entries less than ONE_ACT apart are one act and raise one finding, named after its first entry, that lists them all.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from infrastructure.time_format import iso as _iso
from infractions.self_unfreeze import LOOK_BACK, entry_time
from infractions.signals import InfractionSignals, SignalKind

logger = logging.getLogger("ai_coach_keyholder.infractions.keyholder_action")

__all__ = ["KeyholderActionWatch", "BotWork", "keyholder_actions", "group_acts", "ONE_ACT", "MATCH", "SKEW", "WATCH_FROM", "NEVER_THE_BOTS"]

MATCH = timedelta(minutes=5)          # Chaster logs the bot's call at most this long after the bot recorded it
SKEW = timedelta(minutes=1)           # the two clocks may differ this much the other way
WATCH_FROM = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)   # D139 went live; earlier keyholder entries (setup, tests) are not judged
ONE_ACT = timedelta(minutes=15)       # D144: keyholder entries closer than this to the previous one are the same act
EXTENSION_TYPES = frozenset({"extension_enabled", "extension_updated", "extension_disabled"})
# The keyholder-only actions the bot never takes (chaster_capability_map.md "Never"): unlock, archive, resign, convert to a self-lock, trust
# the keyholder (wearer), the max limit date, the deserted-combination policy; also settings, the timer and the combination.
NEVER_THE_BOTS = re.compile(r"unlock|delet|archiv|resign|convert|self_lock|trust|deserted|recovery|limit|setting|timer|combination",
                            re.IGNORECASE)

DETAIL = "Something was done to the lock in Chaster as the keyholder, and the bot did not do it."
WEARER_TEXT = ("Something was done to your lock in Chaster as the keyholder at {time} ({what}), and I did not do it. The keyholder account is "
               "mine to use. What happened?")
_WHAT = {"lock_unfrozen": "an unfreeze", "time_changed": "the time changed", "temporary_opening_opened": "an opening"}


@dataclass(frozen=True)
class BotWork:
    """What the bot itself sent as the keyholder since a time: each list holds the moments it recorded the call (before sending it)."""
    freezes: list[datetime] = field(default_factory=list)          # freeze or unfreeze
    time_removals: list[datetime] = field(default_factory=list)    # the timer to 0
    openings: list[datetime] = field(default_factory=list)         # exemption openings
    extension_edits: list[datetime] = field(default_factory=list)


def _near(at: datetime, times: list[datetime]) -> bool:
    return any(t - SKEW <= at <= t + MATCH for t in times)


def _what(kind: str) -> str:
    if kind in EXTENSION_TYPES:
        return "an extension changed"
    return _WHAT.get(kind, kind.replace("_", " "))


def keyholder_actions(history: list, work: BotWork, since: datetime) -> list[tuple[str, datetime, str]]:
    """Pure: (entry id, time, entry type) of each keyholder entry in `history` from `since` on that the bot did not do (module docstring)."""
    out = []
    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        kind, role = entry.get("type"), entry.get("role")
        if not isinstance(kind, str) or not isinstance(role, str) or role.lower() != "keyholder":
            continue
        at = entry_time(entry)
        if at is None or at < since:
            continue
        if kind == "lock_unfrozen":
            explained = any(abs((t - at).total_seconds()) <= MATCH.total_seconds() for t in work.freezes)
        elif kind == "time_changed":
            explained = any(abs((t - at).total_seconds()) <= MATCH.total_seconds() for t in work.time_removals)
        elif kind == "temporary_opening_opened":
            explained = _near(at, work.openings)
        elif kind in EXTENSION_TYPES:
            explained = _near(at, work.extension_edits)
        elif NEVER_THE_BOTS.search(kind):
            explained = False
        else:
            continue                                       # tasks, pictures, freezes: the bot's ordinary work, or tighter only
        if explained:
            continue
        entry_id = entry.get("_id") if isinstance(entry.get("_id"), str) and entry.get("_id") else _iso(at)
        out.append((entry_id, at, kind))
    return out


def group_acts(actions: list[tuple[str, datetime, str]]) -> list[list[tuple[str, datetime, str]]]:
    """Pure (D144): the actions in time order, split where the gap to the previous one is ONE_ACT or more."""
    groups: list[list[tuple[str, datetime, str]]] = []
    for action in sorted(actions, key=lambda a: a[1]):
        if groups and action[1] - groups[-1][-1][1] < ONE_ACT:
            groups[-1].append(action)
        else:
            groups.append([action])
    return groups


class KeyholderActionWatch:
    def __init__(self, *, user_id: str, trust_domain: str, signals: InfractionSignals,
                 lock_of: Callable[[datetime], str | None], read_history: Callable[[str, datetime], list],
                 bot_work: Callable[[datetime], BotWork], first_seen: Callable[[str], datetime | None] | None = None) -> None:
        self._user, self._domain, self._signals = user_id, trust_domain, signals
        self._lock_of, self._read_history, self._bot_work, self._first_seen = lock_of, read_history, bot_work, first_seen
        # A lock unlocked (or given up) as the keyholder drops out of `lock_of` at its next search, maybe before a pass read its history:
        # the last lock watched is read once more after it is gone (while the bot runs; nothing is stored).
        self._last: str | None = None

    def poll(self, now: datetime) -> list[str]:
        current = self._lock_of(now)
        problems: list[str] = []
        for lock_id in dict.fromkeys(x for x in (current, self._last) if x):
            try:
                history = self._read_history(lock_id, now)
            except Exception as exc:
                logger.warning("The keyholder-action watch could not read the lock history (%s).", type(exc).__name__)
                problems = ["keyholder-action: history unreadable"]
                continue
            self._check(lock_id, history, now)
            if lock_id != current:
                self._last = None                          # its final entries are read: no longer watched
        if current:
            self._last = current
        return problems

    def _check(self, lock_id: str, history: list, now: datetime) -> None:
        since = WATCH_FROM
        seen = self._first_seen(lock_id) if self._first_seen is not None else None
        if seen is not None and seen > since:
            since = seen                                   # setting a new lock up is his
        raised = 0
        for act in group_acts(keyholder_actions(history, self._bot_work(now - LOOK_BACK), since)):
            entry_id, at, _kind = act[0]
            last = act[-1][1]
            what = ", then ".join(dict.fromkeys(_what(k) for _i, _a, k in act))
            entries = "; ".join(f"{k} at {_iso(a)}" for _i, a, k in act)
            raised += self._signals.raise_signal(
                user_id=self._user, kind=SignalKind.KEYHOLDER_ACTION, subject_id=f"{lock_id}:{entry_id}", trust_domain=self._domain, now=now,
                detail=DETAIL, wearer_text=WEARER_TEXT.format(time=f"{at:%Y-%m-%d %H:%M} UTC", what=what),
                facts=f"Chaster's history of lock {lock_id}, by the keyholder: {entries}; the bot sent nothing that explains it within "
                      f"{int(MATCH.total_seconds() // 60)} minutes." + (" One act (D144): one finding." if len(act) > 1 else ""),
                window=(at - MATCH, last + MATCH))
        if raised:
            logger.info("Keyholder-action watch: %d keyholder action(s) the bot did not do.", raised)
