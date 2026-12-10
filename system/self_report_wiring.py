"""
system/self_report_wiring.py

The deterministic confession path for every wearer (owner 2026-11-12, option A; parity Q8): a message that reads as owning up gets a card
under the model's reply, and only the wearer's "Yes" decides. Hygiene misuse during an opening, and (owner, 2026-11-29: "Token and incident")
coming while locked, which is offered only while the wearer is locked (not during an exemption, a hygiene or partner opening, or a release).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.system.self_report_wiring")

__all__ = ["make_self_reports", "offer_tonight_once"]


def make_self_reports(signals, *, hygiene_domain: str, routine_domain: str, released_now: Callable[[datetime], bool]):
    """(offer(user_id, text, now) -> (card text, buttons) | None, confession_check(text) -> bool)."""
    from infractions.self_report import is_caged_orgasm_confession, is_hygiene_confession
    from infractions.signals import CAGED_ORGASM_QUESTION, SELF_REPORT_QUESTION, SignalKind, self_report_buttons

    def caged(text: str, now: datetime) -> bool:
        if not is_caged_orgasm_confession(text):
            return False
        try:
            return not released_now(now)
        except Exception:
            log_fallback(logger, "Whether the lock is open could not be read; no card is offered for the confession.")
            return False                     # unknown: no card (it never counts by accident)

    def offer(user_id, text, now):
        if is_hygiene_confession(text):
            signal_id = signals.offer_self_report(user_id=user_id, statement=text, trust_domain=hygiene_domain, now=now)
            return (SELF_REPORT_QUESTION, self_report_buttons(signal_id)) if signal_id else None
        if caged(text, now):
            signal_id = signals.offer_self_report(user_id=user_id, statement=text, trust_domain=routine_domain, now=now,
                                                  kind=SignalKind.CAGED_ORGASM)
            return (CAGED_ORGASM_QUESTION, self_report_buttons(signal_id)) if signal_id else None
        return None

    def confession_check(text: str) -> bool:
        return is_hygiene_confession(text) or is_caged_orgasm_confession(text)

    return offer, confession_check


def offer_tonight_once(signals, core, *, user_id: str, routine_domain: str, statement: str, said_at: datetime, now: datetime) -> str | None:
    """Owner, 2026-11-29 ("Apply the new rule to it"): his message of 22:41 gets the card once, as a notification. Never twice."""
    from infractions.signals import CAGED_ORGASM_QUESTION, SignalKind, self_report_buttons
    from infrastructure.database import apply_transition
    from notifications.queue import enqueue_in_transaction
    if signals.has_signal_of_kind(user_id, SignalKind.CAGED_ORGASM):
        return None
    signal_id = signals.offer_self_report(user_id=user_id, statement=statement, trust_domain=routine_domain, now=now,
                                          kind=SignalKind.CAGED_ORGASM, said_at=said_at)
    if not signal_id:
        return None
    apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(
        tx, user_id=user_id, kind="infraction", dedupe_key=f"caged:offer:{signal_id}", now=now, immediate=True,
        text=f"Tonight at 22:41 you wrote: \"{statement[:200]}\"\n\n{CAGED_ORGASM_QUESTION}", actions=self_report_buttons(signal_id)))
    return signal_id
