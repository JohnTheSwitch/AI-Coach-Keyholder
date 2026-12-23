"""
conversation_engine/context_providers/lines_owed_provider.py

D243 (live, 2026-12-19: "What do you mean? I've already written lines today." got "I don't keep a count of your lines here", and earlier
the model said he owed none while 140 were owed): the lines he owes, set by set, and when lines last counted, so the model never denies
them. Read-only, through an injected callable over the lines module's own read API (`lines.service.get_lines_owed`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Callable

from conversation_engine.models import ConversationContextFragment

__all__ = ["LinesOwedContextProvider"]


class LinesOwedContextProvider:
    namespace = "lines_owed"

    def __init__(self, *, read: Callable[[str], dict | None]) -> None:
        self._read = read

    def provide_context(self, *, subject_key: str, now: datetime) -> ConversationContextFragment | None:
        try:
            data = self._read(subject_key)
        except Exception:
            logging.getLogger(__name__).exception("The owed lines could not be read; the context leaves them out.")
            return None
        if data is None:
            return None
        if data.get("release"):                              # D284: lines taken back are old news after a week
            recent = (now - timedelta(days=7)).date().isoformat()
            data = {**data, "release": [r for r in data["release"] if not r["taken_back"] or r["asked"] >= recent]}
        return ConversationContextFragment(namespace=self.namespace, data=data)
