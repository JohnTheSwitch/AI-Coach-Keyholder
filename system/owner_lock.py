"""
system/owner_lock.py

OwnerLockResolver (owner, 2026-11-13): "on its profile there's a premade lock that I can lock into and it recognizes my account."

The keyholder account publishes a shared lock; the owner's main account joins it. With a lock id set to `auto` (RELEASE_LOCK_ID,
PENALTY_FREEZE_LOCK_ID, EXEMPTION_LOCK_ID), the system finds that lock by itself instead of a fixed id that had to be edited for every new lock:

- it lists the locks the connected keyholder account holds (`POST /keyholder/locks/search`, status locked, read-only);
- it takes the ones worn by the owner's own Chaster account (OWNER_CHASTER_ACCOUNT_ID) that are not test locks, and of those the newest;
- a lock worn by ANYONE ELSE is never acted on: the owner is told once per lock. D156 (2026-12-10): `wearer_of(account)` says who it is, so an
  invited person or a wearer gets the next step (accept, pair) and only a person nobody invited gets "release them". Before, the bot told
  him to release the wearer he had just invited;
- several of the owner's locks: the newest is used and the owner is told once; none: nothing acts (every consumer already refuses to act
  without a lock), and the decision log says so.

Single-account mode (owner, 2026-12-05, "Own account + permissions"; `single_account=True`): the connected account IS the owner's own, so the
search is his own active locks (`GET /locks?status=active`, read-only) and only a SELF-lock (a `keyholder` field present and null), locked and
not a test lock, is his. A lock someone else holds as keyholder is never acted on (he is told once). Whether its permissions let him freeze
and unfreeze is checked on every read (system/keyholder_lock_source.py, chaster/self_lock.py).

The choice is kept in memory and refreshed at most every RESOLVE_EVERY; a failed search keeps the last choice (every consumer still checks
the lock's role and state on each read). After a restart the last lock observed for the owner is used until the first search. Nothing here
writes to Chaster.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from chaster.managed_locks import LockRole, parse_lock
from infrastructure.database import Database as CoreDatabase
from infrastructure.decision_log import decision

logger = logging.getLogger("ai_coach_keyholder.system.owner_lock")

__all__ = ["AUTO", "RESOLVE_EVERY", "OwnerLockResolver", "is_auto"]

AUTO = "auto"
RESOLVE_EVERY = timedelta(minutes=10)


def is_auto(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() == AUTO


def _started(raw: dict) -> str:
    for key in ("startDate", "createdAt"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


class OwnerLockResolver:
    # D156: `wearer_of(chaster_account)` -> the tenant (tenancy.models.Tenant) or None, set in the wiring when multi-wearer is on.
    wearer_of: Callable[[str], object | None] | None = None
    # D158: `pair_proven(tenant_id, lock_id, wearer_account)` -> a pairing result or None (system/lock_pairing.py); None here: nobody pairs by itself.
    pair_proven: Callable[[str, str, str], object | None] | None = None

    def __init__(self, core: CoreDatabase, *, owner_chaster_id: str, keyholder_user_id: str, keyholder_tokens, lock_client,
                 clock, notify: Callable[[str, str], None] | None = None, single_account: bool = False) -> None:
        """`notify(key, text)` tells the owner (deduplicated by key by the caller's queue)."""
        self._single = single_account
        self._core = core
        self._owner = owner_chaster_id.strip()
        self._kh_user = keyholder_user_id
        self._tokens = keyholder_tokens
        self._client = lock_client
        self._clock = clock
        self._notify = notify
        self._choice: str | None = None
        self._resolved_at: datetime | None = None
        self._told: set[str] = set()
        self._searched = False                  # after the first successful search, "none" really means none (no fallback to the database)

    # ------------------------------------------------------------------ reads

    def cached(self) -> str | None:
        """The current choice without any network call (after a restart: the last lock observed for the owner)."""
        if self._choice is None and not self._searched:
            with self._core.transaction() as tx:
                row = tx.fetch_one("SELECT lock_id FROM managed_lock_observations WHERE wearer_chaster_id = ? AND outcome = 'observed' "
                                   "ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (self._owner,))
            self._choice = row["lock_id"] if row is not None else None
        return self._choice

    def current(self, now: datetime | None = None) -> str | None:
        """The owner's lock; searches again when the last search is older than RESOLVE_EVERY. Never raises."""
        now = now or self._clock.now()
        if self._resolved_at is None or now - self._resolved_at >= RESOLVE_EVERY:
            self._resolved_at = now
            try:
                self._resolve(now)
            except Exception:
                logger.warning("Finding the owner's lock failed; keeping the last one.", exc_info=True)
        return self.cached()

    def known_unlocked(self, now: datetime | None = None) -> bool:
        """Owner, 2026-11-18 ("no check-ins while not locked"): True only when a search succeeded and found no lock of the owner's. A fresh
        start before the first search, or a failed first search, is never "unlocked" (check-ins go on), so an outage is never a free pass."""
        return self.current(now) is None and self._searched

    # ------------------------------------------------------------------ internals

    def _own_locks(self, now: datetime) -> list[tuple[str, str]]:
        """Single-account mode: (start, id) of each of his own locked self-locks that is not a test lock."""
        raws = self._tokens.call_with_token(self._kh_user, now=now, operation=lambda token: self._client.list_active_locks(access_token=token))
        self._searched = True
        mine: list[tuple[str, str]] = []
        for raw in raws or []:
            lock = parse_lock(raw, LockRole.WEARER)
            if lock is None or lock.status != "locked" or lock.is_test_lock is not False:
                continue
            if not isinstance(raw, dict) or "keyholder" not in raw or raw["keyholder"] is not None:
                if lock.keyholder_chaster_id:
                    self._tell(f"owner_lock:held:{lock.lock_id}", "You wear a lock someone else holds as keyholder. The coach never acts on it; "
                                                                  "it acts only on your own self-lock.")
                continue
            mine.append((_started(raw), lock.lock_id))
        return mine

    def _resolve(self, now: datetime) -> None:
        if self._single:
            self._choose(self._own_locks(now))
            return
        raws = self._tokens.call_with_token(self._kh_user, now=now, operation=lambda token: self._client.search_keyholder_locks(access_token=token, status="locked"))
        self._searched = True
        mine: list[tuple[str, str]] = []
        others: list[tuple[str, object]] = []
        for raw in raws or []:
            lock = parse_lock(raw, LockRole.KEYHOLDER)
            if lock is None:
                continue
            if lock.wearer_chaster_id != self._owner:
                others.append((_started(raw), lock))
                continue
            if lock.is_test_lock is True:
                continue
            mine.append((_started(raw), lock.lock_id))
        held = {lock.lock_id for _start, lock in others}
        for _start, lock in sorted(others, key=lambda o: o[0], reverse=True):            # the newest first: that one is paired
            self._someone_else(lock, held)
        self._choose(mine)

    def _someone_else(self, lock, held: set[str]) -> None:
        tenant = None
        if self.wearer_of is not None and lock.wearer_chaster_id:
            try:
                tenant = self.wearer_of(lock.wearer_chaster_id)
            except Exception:
                logger.warning("Whose lock %s is could not be looked up; nothing is said about it on this pass.", lock.lock_id, exc_info=True)
                return
        if tenant is None:
            self._tell(f"owner_lock:foreign:{lock.lock_id}",
                       f"Someone you haven't invited ({lock.wearer_username or 'unknown account'}) is locked in a lock your keyholder account "
                       "holds. The system never acts on it. Release them in Chaster, or, if you know them, invite them.")
        elif tenant.status.value == "invited":
            self._tell(f"owner_lock:invited:{lock.lock_id}",
                       f"{tenant.display_name} is locked in a lock your keyholder account holds, but hasn't accepted the invitation yet, so "
                       "nothing acts on that lock. They need to reply `accept` to the invitation; then the lock can be paired.")
        elif tenant.lock_id != lock.lock_id and not self._paired_by_itself(tenant, lock, held):
            self._tell(f"owner_lock:unpaired:{lock.lock_id}",
                       f"{tenant.display_name} is locked in a lock your keyholder account holds that isn't paired with them, so nothing acts on it. "
                       f"Pair it with `py -m cli tenants pair {tenant.id} {lock.lock_id}`; they confirm it with `confirm lock`.")

    def _paired_by_itself(self, tenant, lock, held: set[str]) -> bool:
        """D158: the wearer's own lock is paired without anybody's command when Chaster proves it is theirs. A lock still held stays paired."""
        if self.pair_proven is None or lock.is_test_lock is True or tenant.status.value != "active" or tenant.lock_id in held:
            return False
        try:
            result = self.pair_proven(tenant.id, lock.lock_id, lock.wearer_chaster_id)
        except Exception:
            logger.warning("Pairing lock %s by itself failed.", lock.lock_id, exc_info=True)
            return False
        if result is None or result.outcome.value != "paired_confirmed":
            return False
        self._tell(f"owner_lock:paired:{lock.lock_id}", f"{tenant.display_name}'s lock is paired with them now; they don't have to confirm anything. "
                                                        "Lock actions for them still need your clearance, once per person.")
        return True

    def _choose(self, mine: list[tuple[str, str]]) -> None:
        if not mine:
            if self._choice is not None:
                decision("chaster", "The owner's lock is no longer among the active locks the keyholder holds: nothing acts on a lock now.",
                         previous_lock_id=self._choice)
            self._choice = None
            return
        mine.sort()
        chosen = mine[-1][1]
        if len(mine) > 1:
            self._tell(f"owner_lock:several:{chosen}", ("You wear more than one active self-lock." if self._single else
                                                        "You wear more than one active lock held by your keyholder account.")
                       + " The system now uses the newest one.")
        if chosen != self._choice:
            decision("chaster", "The owner's lock was recognised.", lock_id=chosen, previous_lock_id=self._choice, candidates=len(mine))
        self._choice = chosen

    def _tell(self, key: str, text: str) -> None:
        if key in self._told:
            return
        self._told.add(key)
        decision("chaster", text, key=key)
        if self._notify is not None:
            try:
                self._notify(key, text)
            except Exception:
                logger.warning("Telling the owner about a lock failed.", exc_info=True)
