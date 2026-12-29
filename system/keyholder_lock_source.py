"""
system/keyholder_lock_source.py

KeyholderLockObservationSource (owner, 2026-11-10): the owner's own system observes ONE configured lock (`RELEASE_LOCK_ID`) as its keyholder, so the
release engine can work on a lock whose wearer never connected a Chaster account to this bot. It is the single-wearer counterpart of
system/managed_lock_source.py and gives the executor, the release tick and the rules snapshot the same `get_latest()` / `refresh(now)` pair.

The read is `GET /locks/{lockId}` with the keyholder connection (verified live 2026-11-03 for both roles). It is accepted as usable only when:

  the answer is the configured lock, the connected account's `role` on it is `keyholder`, and it is reported `locked`.

Outcomes are written to `managed_lock_observations` (migration 035), whose `source` value `keyholder_search` means "read through the keyholder
connection"; that table's CHECK has no other keyholder value. Anything but `observed` makes `get_latest()` return None, and every consumer already
refuses to act without an observation (fail closed). The executor keeps its own freshness, locked, keyholder and frozen-state checks, and still only
freezes or unfreezes: nothing here can unlock a lock or change its time.

Single-account mode (owner, 2026-12-05, "Own account + permissions"; `single_account=True`): the connected account is the wearer's own, and the
lock is his self-lock. A read is usable only when chaster/self_lock.py confirms it: this lock, `role` wearer, no keyholder, the wearer may
freeze, unfreeze AND edit extensions, and it is locked. Its observation then says `has_keyholder=False, self_controlled=True` (chaster.models.bot_holds), so
the executor and the release tick act on it; the timer to 0 stays keyholder-only.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from chaster.lock_client import ChasterLockClient
from chaster.models import ChasterProviderObservation, ChasterProviderStatus
from infrastructure.clock import Clock
from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from system.managed_lock_source import PROVIDER, LockCheck, _time, _user_id

logger = logging.getLogger("ai_coach_keyholder.system.keyholder_lock_source")

__all__ = ["KeyholderLockObservationSource", "check_keyholder_lock", "check_own_lock", "get_lock_stayed_locked", "get_relocked_since", "get_unlocked_throughout", "get_reads_between", "describe_records"]

SOURCE = "keyholder_search"


def check_own_lock(raw: object, *, lock_id: str) -> str:
    """Single-account mode: the same three outcomes from chaster/self_lock.py (a self-lock without the wearer's freeze, unfreeze and extension
    permissions is a mismatch: nothing may act on it)."""
    from chaster.self_lock import SelfLockCheck, check_self_lock
    result = check_self_lock(raw, lock_id=lock_id)
    return {SelfLockCheck.OK: LockCheck.OBSERVED, SelfLockCheck.NOT_LOCKED: LockCheck.NOT_FOUND}.get(result, LockCheck.MISMATCH)


def check_keyholder_lock(raw: object, *, lock_id: str) -> str:
    """Pure check of one `GET /locks/{id}` body: observed, mismatch (another lock, or this account is not its keyholder) or not_found (not locked)."""
    if not isinstance(raw, dict) or raw.get("_id") != lock_id or raw.get("role") != "keyholder":
        return LockCheck.MISMATCH
    if raw.get("status") != "locked":
        return LockCheck.NOT_FOUND
    return LockCheck.OBSERVED


def get_reads_between(core: CoreDatabase, start: datetime, end: datetime) -> list[str]:
    """Read-only: when the bot read the lock from Chaster successfully between `start` and `end` (ISO, oldest first)."""
    with core.transaction() as tx:
        return [r["fetched_at"] for r in tx.fetch_all("SELECT fetched_at FROM managed_lock_observations WHERE outcome = 'observed' AND fetched_at >= ? "
                                                      "AND fetched_at <= ? ORDER BY fetched_at", (_iso(start), _iso(end)))]


def describe_records(core: CoreDatabase, start: datetime, end: datetime) -> str:
    """Owner, 2026-11-30 ("Must match the records"): one sentence for the judge on what the bot saw in a finding's window. The bot reads the
    lock about every 10 minutes while it runs, so a long stretch without a read means the bot was off or Chaster could not be reached."""
    from infrastructure.time_format import parse_iso
    reads = [parse_iso(r) for r in get_reads_between(core, start, end)]
    points = [start, *reads, end]
    gap = max(((b - a).total_seconds() / 60 for a, b in zip(points, points[1:])), default=0)
    if not reads:
        return ("Records: no successful Chaster read by the bot in that window (the bot was off or Chaster could not be reached).")
    tail = (f" The longest stretch without a read was {int(gap)} minutes (the bot was off or Chaster unreachable then)." if gap > 30
            else " Chaster and the bot were working throughout.")
    return f"Records: the bot read the lock from Chaster successfully {len(reads)} times in that window.{tail}"


def get_lock_stayed_locked(core: CoreDatabase, since: datetime, until: datetime) -> bool | None:
    """Owner, 2026-11-16: a release he never used. True when the lock observed at `since` was seen only as locked from then on, at least
    once at or after `until`; False when it was seen in any other state (opened, ended) or a different lock was seen after `until`; None
    when nothing tells (no reading before `since` or none after `until` yet). Read-only."""
    with core.transaction() as tx:
        before = tx.fetch_one("SELECT lock_id FROM managed_lock_observations WHERE outcome = 'observed' AND fetched_at <= ? "
                              "ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (_iso(since),))
        if before is None:
            return None
        rows = tx.fetch_all("SELECT lock_id, status, fetched_at FROM managed_lock_observations WHERE outcome = 'observed' AND fetched_at > ? "
                            "ORDER BY fetched_at, rowid", (_iso(since),))
    later = [r for r in rows if r["fetched_at"] >= _iso(until)]
    if not later:
        return None
    if any(r["lock_id"] == before["lock_id"] and r["status"] != "locked" for r in rows) or later[-1]["lock_id"] != before["lock_id"]:
        return False
    return True


RELEASE_OVER = timedelta(hours=24)       # still the same lock, locked, this long after a release: it is over, opened or not


def get_relocked_since(core: CoreDatabase, release_at: datetime) -> datetime | None:
    """D273: when he was locked again after a release: the first reading of a new lock, or of the same lock RELEASE_OVER later. None: not known
    yet. Read-only."""
    with core.transaction() as tx:
        before = tx.fetch_one("SELECT lock_id FROM managed_lock_observations WHERE outcome = 'observed' AND fetched_at <= ? "
                              "ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (_iso(release_at),))
        row = tx.fetch_one("SELECT fetched_at FROM managed_lock_observations WHERE outcome = 'observed' AND status = 'locked' AND fetched_at > ? "
                           "AND ((? IS NOT NULL AND lock_id != ?) OR fetched_at >= ?) ORDER BY fetched_at, rowid LIMIT 1",
                           (_iso(release_at), before["lock_id"] if before else None, before["lock_id"] if before else None,
                            _iso(release_at + RELEASE_OVER)))
    return None if row is None else _parse_iso(row["fetched_at"])


def get_new_lock_since(core: CoreDatabase, at: datetime) -> datetime | None:
    """D318: the first reading, locked, of another lock than the one read last at `at`. None: none yet, or no lock was known at `at`. Read-only."""
    with core.transaction() as tx:
        before = tx.fetch_one("SELECT lock_id FROM managed_lock_observations WHERE outcome = 'observed' AND fetched_at <= ? "
                              "ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (_iso(at),))
        row = None if before is None else tx.fetch_one(
            "SELECT fetched_at FROM managed_lock_observations WHERE outcome = 'observed' AND status = 'locked' AND fetched_at > ? AND lock_id != ? "
            "ORDER BY fetched_at, rowid LIMIT 1", (_iso(at), before["lock_id"]))
    return None if row is None else _parse_iso(row["fetched_at"])


def get_unlocked_throughout(core: CoreDatabase, start: datetime, end: datetime) -> bool:
    """Owner, 2026-11-18: a day without a lock counts like a vacation day. True only when the lock was known to have ended by `start` and no
    reading in (start, end] saw a lock locked. Known ended: the last reading at or before `start` said the lock was no longer locked, or
    (live, 2026-11-28) a later reading of that same lock carries Chaster's own `unlockedAt` at or before `start` (the bot was off when it
    ended). No reading before `start` (nothing known), or the bot off while still locked with no end recorded by Chaster, is never
    "unlocked". Read-only."""
    with core.transaction() as tx:
        before = tx.fetch_one("SELECT lock_id, outcome, status FROM managed_lock_observations WHERE fetched_at <= ? "
                              "ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (_iso(start),))
        if before is None:
            return False
        if before["outcome"] == "observed" and before["status"] == "locked":
            ended = tx.fetch_one("SELECT 1 FROM managed_lock_observations WHERE lock_id = ? AND ended_at IS NOT NULL AND ended_at <= ? LIMIT 1",
                                 (before["lock_id"], _iso(start)))
            if ended is None:
                return False
        seen = tx.fetch_one("SELECT 1 FROM managed_lock_observations WHERE outcome = 'observed' AND status = 'locked' AND fetched_at > ? "
                            "AND fetched_at <= ? LIMIT 1", (_iso(start), _iso(end)))
    return seen is None


class KeyholderLockObservationSource:
    def __init__(self, db_path: str | Path, *, core: CoreDatabase, lock_id: str, wearer_user_id: str, keyholder_user_id: str,
                 keyholder_tokens, lock_client: ChasterLockClient, clock: Clock, resolver=None, single_account: bool = False) -> None:
        """`resolver` (system/owner_lock.py, owner 2026-11-13): when given, the lock is the owner's recognised lock instead of `lock_id`.
        `single_account`: the connected account wears the lock itself (see the module docstring)."""
        self._single = single_account
        self.db_path = Path(db_path)
        self._core = core
        self._fixed_lock_id = lock_id
        self._resolver = resolver
        self._wearer = wearer_user_id
        self._kh_user = keyholder_user_id
        self._tokens = keyholder_tokens
        self._client = lock_client
        self._clock = clock

    @property
    def _lock_id(self) -> str | None:
        return self._resolver.cached() if self._resolver is not None else self._fixed_lock_id

    def get_latest(self) -> ChasterProviderObservation | None:
        if self._lock_id is None:
            return None
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM managed_lock_observations WHERE lock_id = ? ORDER BY fetched_at DESC, rowid DESC LIMIT 1", (self._lock_id,))
        if row is None or row["outcome"] != LockCheck.OBSERVED:
            return None
        if self._single and row["keyholder_chaster_id"] is not None:
            return None                                     # a reading from a keyholder setup is never taken for a self-lock
        return ChasterProviderObservation(
            id=row["id"], connection_id=self._wearer, provider=PROVIDER, chaster_lock_id=row["lock_id"],
            status=ChasterProviderStatus(row["status"]), fetched_at=_parse_iso(row["fetched_at"]), created_at=_parse_iso(row["created_at"]),
            is_frozen=None if row["is_frozen"] is None else bool(row["is_frozen"]), has_keyholder=not self._single,
            end_date=_time(row["end_date"]), frozen_at=_time(row["frozen_at"]), self_controlled=True if self._single else None,
        )

    def refresh(self, now: datetime) -> str | None:
        """Reads and records the lock once. None when nothing could be read: nothing is recorded and the last state simply goes stale."""
        if self._resolver is not None:
            self._resolver.current(now)
        lock_id = self._lock_id
        old = self._ended_unread(now, lock_id)
        if old is not None:
            outcome = self._read(old, now)                  # the previous lock first, so its end is on record
            if lock_id is None:
                return outcome
        if lock_id is None:
            return None
        return self._read(lock_id, now)

    def _read(self, lock_id: str, now: datetime) -> str | None:
        try:
            raw = self._tokens.call_with_token(self._kh_user, now=now, operation=lambda token: self._client.get_lock(access_token=token, lock_id=lock_id))
        except Exception as exc:
            logger.warning("Reading the release lock as its keyholder failed (%s).", type(exc).__name__, exc_info=True)
            return None
        outcome = (check_own_lock if self._single else check_keyholder_lock)(raw, lock_id=lock_id)
        if outcome != LockCheck.OBSERVED:
            logger.warning("Release lock check: %s; nothing will act on this lock.", outcome)
        usable = outcome == LockCheck.OBSERVED
        frozen = raw.get("isFrozen") if usable and isinstance(raw.get("isFrozen"), bool) else None
        # Live, 2026-11-28: Chaster's own end time of a lock that is no longer locked (provider-reported), for get_unlocked_throughout.
        ended = _time(raw.get("unlockedAt")) if outcome == LockCheck.NOT_FOUND and isinstance(raw, dict) else None
        with self._core.transaction() as tx:
            tx.execute(
                "INSERT INTO managed_lock_observations (id, lock_id, outcome, source, status, is_frozen, frozen_at, end_date, "
                "wearer_chaster_id, keyholder_chaster_id, fetched_at, created_at, ended_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), lock_id, outcome, SOURCE, "locked" if usable else None, None if frozen is None else int(frozen),
                 _iso(_time(raw.get("frozenAt"))) if usable and _time(raw.get("frozenAt")) else None,
                 _iso(_time(raw.get("endDate"))) if usable and _time(raw.get("endDate")) else None,
                 _user_id(raw.get("user")) if isinstance(raw, dict) else None, _user_id(raw.get("keyholder")) if isinstance(raw, dict) else None,
                 _iso(now), _iso(self._clock.now()), _iso(ended) if ended else None))
        return outcome

    def _ended_unread(self, now: datetime, current: str | None) -> str | None:
        """Live, 2026-11-28: the owner's lock ended while the bot was off, and the search afterwards simply found no lock (or already his next
        lock), so nothing ever read the old lock again and its last reading still said "locked". When the newest reading is a locked one of a
        lock that is no longer his current one (a search found none, or a different one), that lock is read once more, so its end and
        Chaster's `unlockedAt` get recorded. None otherwise."""
        if self._resolver is None:
            return None
        if current is None and not getattr(self._resolver, "known_unlocked", lambda _n=None: False)(now):
            return None
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT lock_id, outcome, status FROM managed_lock_observations ORDER BY fetched_at DESC, rowid DESC LIMIT 1")
        if row is None or row["outcome"] != LockCheck.OBSERVED or row["status"] != "locked" or row["lock_id"] == current:
            return None
        return row["lock_id"]
