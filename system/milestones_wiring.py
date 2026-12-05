"""
system/milestones_wiring.py

D116 (owner, 2026-12-05): wires the milestone cards. The owner's lock age comes from the release engine (when the bot first saw the lock)
and counts only while a lock search finds him locked. Another wearer's comes from their managed lock source (`lock_days`: since the bot first
saw their paired lock locked, while it still does).
"""

from __future__ import annotations

from datetime import datetime

from milestones.service import Milestones, get_tasks_done

__all__ = ["build_milestones", "lock_days_from"]


def lock_days_from(owner_lock, first_seen_at):
    """`lock_days(now)` for Milestones: (lock id, days since first seen) while known locked; None while unlocked or unknown."""
    def lock_days(now: datetime) -> tuple[str, float] | None:
        if owner_lock is None or owner_lock.known_unlocked(now):
            return None
        lock_id = owner_lock.current(now)
        first = first_seen_at(lock_id) if lock_id else None
        return None if first is None else (lock_id, (now - first).total_seconds() / 86400)
    return lock_days


def build_milestones(core, *, user_id: str, owner_lock=None, release_task=None, lock_days=None) -> Milestones:
    from features.service import get_feature_on
    engine = getattr(release_task, "engine", None)
    if lock_days is None and owner_lock is not None and engine is not None:
        lock_days = lock_days_from(owner_lock, engine.get_first_seen_at)
    return Milestones(core, user_id=user_id, lock_days=lock_days, tasks_done=lambda: get_tasks_done(core, user_id),
                      on=lambda: get_feature_on(core, user_id, "milestones"))
