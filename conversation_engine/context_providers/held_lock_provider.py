"""
conversation_engine/context_providers/held_lock_provider.py

Bug fix 2026-11-16: the owner's Discord account is connected to the keyholder's Chaster account, so the model saw no lock of his and told him
"You're not literally locked". This provider gives the keyholder's latest observation of his lock (status and whether it is frozen), labelled
provider-reported. Read-only, through an injected callable, so conversation_engine imports nothing from system/ or chaster/.

D196 (live, 2026-12-12: "So you broke the rule... you're still locked" while his cage was off for an exemption): Chaster shows a lock opened for an
exemption as locked, so `opening(user_id, now)` adds that the cage is off, until when, and whether that time is over.
"""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Callable

from conversation_engine.models import ConversationContextFragment

__all__ = ["HeldLockContextProvider"]


class HeldLockContextProvider:
    namespace = "held_lock"

    def __init__(self, *, get_latest: Callable[[], object | None], opening: Callable[[str, datetime], dict | None] | None = None,
                 last_release: Callable[[str, datetime], dict | None] | None = None) -> None:
        self._get = get_latest
        self._opening = opening
        self._last_release = last_release                  # D329

    def provide_context(self, *, subject_key: str, now: datetime) -> ConversationContextFragment | None:
        obs = self._get()
        status = getattr(getattr(obs, "status", None), "value", None) if obs is not None else None
        opening = None
        if self._opening is not None:
            try:
                opening = self._opening(subject_key, now)
            except Exception:
                logging.getLogger(__name__).exception("Whether the cage is off for an exemption could not be read; the lock facts leave it out.")
        release = None
        if self._last_release is not None:
            try:
                release = self._last_release(subject_key, now)
            except Exception:
                logging.getLogger(__name__).exception("The last release could not be read; the lock facts leave it out.")
        if status not in ("locked", "unlocked") and opening is None and release is None:
            return None
        data = {"status": status, "frozen": bool(getattr(obs, "is_frozen", False))}
        if opening is not None:
            data["opening"] = opening
        if release is not None:
            data["last_release"] = release
        return ConversationContextFragment(namespace=self.namespace, data=data)
