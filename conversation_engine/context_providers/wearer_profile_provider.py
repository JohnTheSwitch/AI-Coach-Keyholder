"""
conversation_engine/context_providers/wearer_profile_provider.py

WearerProfileContextProvider (D160, live 2026-12-10): another wearer asked whether they should add tasks to their lock and the model, which knew
neither who sets them nor what this person likes, told them to. This read-only fragment holds what they told the system about themselves and who
gives the tasks. It takes an injected callable, so conversation_engine imports nothing from kinks or obedience; it can change nothing.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from conversation_engine.models import ConversationContextFragment
from infrastructure.pass_errors import log_fallback


__all__ = ["WearerProfileContextProvider"]

logger = logging.getLogger("ai_coach_keyholder.conversation")


class WearerProfileContextProvider:
    namespace = "wearer_profile"

    def __init__(self, *, read: Callable[[], dict | None]) -> None:
        self._read = read

    def provide_context(self, *, subject_key: str, now: datetime) -> ConversationContextFragment | None:
        try:
            data = self._read()
        except Exception:
            log_fallback(logger, "The wearer's own profile could not be read; the conversation goes on without it.")
            return None
        return None if data is None else ConversationContextFragment(namespace=self.namespace, data=data)
