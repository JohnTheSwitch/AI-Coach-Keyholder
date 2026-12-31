"""
system/self_report_wiring.py

The deterministic confession path for every wearer (owner 2026-11-12, option A; parity Q8): a message that reads as owning up gets a card
under the model's reply, and only the wearer's "Yes" decides. Hygiene misuse during an opening, and (owner, 2026-11-29: "Token and incident")
coming while locked, which is offered only while the wearer is locked (not during an exemption, a hygiene or partner opening, or a release).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Callable
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.system.self_report_wiring")

__all__ = ["make_self_reports", "offer_tonight_once", "last_release_reader", "just_released_reader"]

SPOKEN_OF = timedelta(hours=48)              # D329: how long after a release the model is told of it and may not deny it
CARD_FREE = timedelta(hours=24)              # ...and the newest opening being a release, words about it are no hygiene confession
AFTER_RELOCK = timedelta(hours=2)            # ...nor, this soon after the relock, coming while locked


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


def last_release_reader(cfg, core):
    """D329: the release of the last two days, in words for the model ("today at 16:16"), or None. Read-only."""
    from exemptions.service import get_last_release
    from system.composition import window_config_from
    window = window_config_from(cfg)

    def read(user_id, now):
        release = get_last_release(core, user_id, now - SPOKEN_OF)
        if release is None:
            return None

        def said(at):
            local, days = window.local(at), (window.local(now).date() - window.local(at).date()).days
            return ("today" if days == 0 else "yesterday" if days == 1 else local.strftime("on %A")) + local.strftime(" at %H:%M")
        return {"from": said(release["opened_at"]), "relocked": said(release["relocked_at"]) if release["relocked_at"] is not None else None}
    return read


def just_released_reader(core, user_id: str):
    """D329: (text kind, now) -> True when words about coming belong to a release: 'hygiene' while the newest opening of the last day is a
    release, 'caged' while that release runs or ended less than AFTER_RELOCK ago."""
    from exemptions.service import get_last_release

    def read(kind: str, now: datetime) -> bool:
        release = get_last_release(core, user_id, now - CARD_FREE)
        if release is None or not release["newest"]:
            return False
        return kind == "hygiene" or release["relocked_at"] is None or now - release["relocked_at"] <= AFTER_RELOCK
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
                      exemption_open: Callable[[datetime], bool] | None = None, just_released: Callable[[str, datetime], bool] | None = None):
    """(offer(user_id, text, now) -> (card text, buttons) | None, confession_check(text, now) -> 'hygiene' | 'caged' | None). `exemption_open`:
    the cage is off for an exemption now (D196: the card says so). `just_released` (D329): the words belong to a release they were given."""
    from infractions.self_report import is_caged_orgasm_confession, is_hygiene_confession
    from infractions.signals import (CAGED_ORGASM_QUESTION, EXEMPTION_ORGASM_DETAIL, EXEMPTION_ORGASM_QUESTION, SELF_REPORT_QUESTION, SignalKind,
                                     self_report_buttons)

    def during_exemption(now: datetime) -> bool:
        try:
            return exemption_open is not None and bool(exemption_open(now))
        except Exception:
            log_fallback(logger, "Whether the cage is off for an exemption could not be read; the card says 'while locked'.")
            return False

    def of_a_release(kind: str, text: str, now: datetime | None) -> bool:
        if just_released is None or now is None or re.search(r"\b(?:in(?:side)? (?:the|my) (?:cage|device|belt)|while (?:i was |being )?(?:still )?(?:locked|caged))\b", text, re.IGNORECASE):
            return False
        try:
            return bool(just_released(kind, now))
        except Exception:
            log_fallback(logger, "Whether the lock was open for a release could not be read; the usual card applies.")
            return False

    def hygiene(text: str, now: datetime | None) -> bool:
        return is_hygiene_confession(text) and not of_a_release("hygiene", text, now)

    def caged(text: str, now: datetime) -> bool:
        if not is_caged_orgasm_confession(text) or of_a_release("caged", text, now):
            return False
        try:
            return not released_now(now)
        except Exception:
            log_fallback(logger, "Whether the lock is open could not be read; no card is offered for the confession.")
            return False                     # unknown: no card (it never counts by accident)

    def offer(user_id, text, now):
        if hygiene(text, now):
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
        if hygiene(text, now):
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
