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


def opening_reader(cfg, core):
    """D196: the cage is off for an exemption or a hygiene break (and until when, on their clock), for the model's lock facts.
    D291 (live, 2026-12-24): a message from the hours the bot was off is answered before the opening is settled, so someone back in the cage for
    hours was told to relock. `read.chaster` (set once the exemptions exist) looks an overdue opening up in Chaster first."""
    from exemptions.service import get_opening_for_context
    from system.composition import window_config_from
    window = window_config_from(cfg)

    def clock(at):
        return window.local(at).strftime("%H:%M")

    def read(user_id, now):
        opening = get_opening_for_context(core, user_id, now, clock)
        if opening is None or not opening["overdue"] or read.chaster is None:
            return opening
        try:
            seen = read.chaster(user_id, now)
        except Exception:
            log_fallback(logger, "Whether an overdue opening was relocked could not be read; the stored state stands.")
            return opening
        if seen is None or seen.is_open:
            return opening
        return {**opening, "overdue": False, "relocked": True, "relocked_at": clock(seen.relocked_at) if seen.relocked_at is not None else None}

    read.chaster = None
    return read


def exemption_until_reader(cfg, core):
    """D219: while a wear exemption (not a hygiene break) is in force, when it ends on their clock ("Fri 06:49"); else None. Read-only."""
    from exemptions.service import get_opening_for_context
    from system.composition import window_config_from
    window = window_config_from(cfg)

    def read(user_id, now):
        opening = get_opening_for_context(core, user_id, now, lambda at: window.local(at).strftime("%a %H:%M"))
        return opening["until"] if opening is not None and opening["kind"] == "exemption" else None
    return read

def opening_allows_coming(kind: str | None) -> bool:
    """Owner, 2026-11-29: coming is fine while he is open for a hygiene break (its own misuse rule covers it). D196 (owner, 2026-12-13, yes): not
    while the cage is off for an exemption, which counts like coming while locked ("An exemption is for wearing")."""
    return kind is not None and kind != "exemption"


def make_self_reports(signals, *, hygiene_domain: str, routine_domain: str, released_now: Callable[[datetime], bool],
                      exemption_open: Callable[[datetime], bool] | None = None):
    """(offer(user_id, text, now) -> (card text, buttons) | None, confession_check(text, now) -> 'hygiene' | 'caged' | None). `exemption_open`:
    the cage is off for an exemption now (D196: the card says so)."""
    from infractions.self_report import is_caged_orgasm_confession, is_hygiene_confession
    from infractions.signals import (CAGED_ORGASM_QUESTION, EXEMPTION_ORGASM_DETAIL, EXEMPTION_ORGASM_QUESTION, SELF_REPORT_QUESTION, SignalKind,
                                     self_report_buttons)

    def during_exemption(now: datetime) -> bool:
        try:
            return exemption_open is not None and bool(exemption_open(now))
        except Exception:
            log_fallback(logger, "Whether the cage is off for an exemption could not be read; the card says 'while locked'.")
            return False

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
            off = during_exemption(now)
            signal_id = signals.offer_self_report(user_id=user_id, statement=text, trust_domain=routine_domain, now=now,
                                                  kind=SignalKind.CAGED_ORGASM, detail=EXEMPTION_ORGASM_DETAIL if off else None)
            return ((EXEMPTION_ORGASM_QUESTION if off else CAGED_ORGASM_QUESTION), self_report_buttons(signal_id)) if signal_id else None
        return None

    def confession_check(text: str, now: datetime | None = None) -> str | None:
        """D196: 'caged' only when coming counts at `now` (not during a release, or a hygiene or partner opening): the model was told he broke
        the rule when he hadn't."""
        if is_hygiene_confession(text):
            return "hygiene"
        if is_caged_orgasm_confession(text) and (now is None or caged(text, now)):
            return "caged"
        return None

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
