"""
conversation_engine/context_providers/check_ins_provider.py

D293 (live, 2026-12-24): "Did you register a check-in today?" reached a model that had no word about check-ins. Today's, from the records
(supervision.checkins.CheckInService.today_text), through an injected callable. Only what was already asked: never that more will come, or when.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from conversation_engine.models import ConversationContextFragment

__all__ = ["CheckInsTodayContextProvider"]


class CheckInsTodayContextProvider:
    namespace = "check_ins"

    def __init__(self, *, read: Callable[[str, datetime], str | None]) -> None:
        self._read = read

    def provide_context(self, *, subject_key: str, now: datetime) -> ConversationContextFragment | None:
        try:
            text = self._read(subject_key, now)
        except Exception:
            logging.getLogger(__name__).exception("Today's check-ins could not be read; the context leaves them out.")
            return None
        return ConversationContextFragment(namespace=self.namespace, data={"text": text}) if text else None
