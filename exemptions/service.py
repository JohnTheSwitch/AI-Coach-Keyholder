"""
exemptions/service.py

The Temporary Wear Exemption workflow (philosophy 3.6), from the wearer's first message to the Penalty Engine's existing `freeze()`:

    "I need an exemption" -> reason button -> length button -> the keyholder's card -> Approve -> `freeze(temporary_wear_exemption, expires_at)`

Everything after that already existed and is reused: `penalty_window.frozen` -> `rules_engine/penalty_hold.py` -> an unfreeze intent -> the penalty barrier, under the
runtime halt. When the exemption ends, by time or by the wearer's "I'm back", the window's `resumed` event raises the barrier again. No hour is added or removed anywhere: a pause is a Penalty
Window freeze, and the redemption hold stays on (Zero-Time-Modification).

**It opens the lock (owner, 2026-11-04).** Lifting a freeze leaves a lock locked, so an approved exemption also triggers a hygiene opening through the injected `opening` port
(`chaster_execution/temporary_opening.py`), with or without a Penalty Window. "I'm back" is checked against Chaster, not believed: a lock still open keeps the exemption running, and a relock is
compared with the approved time by Chaster's own log. A late relock goes to `infraction_signals`, where the wearer can still say it was a health need, and a keyholder decides; it never moves time.
Chaster can show that the lock was relocked in the app, not that the device is on. That is the limit of this check.

**Who decides.** The keyholder, by button (3.2, and 2.5: a person decides, a model never does). `decide()` reads the request and nothing else: it cannot see whether a
Penalty Window exists (invariant I7), so a request is treated the same inside and outside one. Applying the decision is a separate step, `tick()`.

**Not a gate on safety.** This is for planned life. A health or safety need never waits for this (3.9, 3.10), and every message here says so.

An exemption approved while no window runs is simply recorded as in force, and `tick()` pauses a window that starts during it.

**Asking for a hygiene opening (owner, 2026-11-04)** uses this same path, as a row with its own `kind`. The phrase only brings up buttons: a question must never open a lock, so a press is what commits.
Within the weekly allowance the press opens at once. Past it, the press asks the keyholder. A health need is the other button: Mandatory Access (philosophy 3.9), never limited, counted or judged, and
its opening is not checked for lateness. A hygiene break does not pause a Penalty Window: that is what an exemption is for.
"""

from __future__ import annotations

import hmac
import logging
import re
from datetime import datetime, time, timedelta, timezone
from enum import StrEnum
import json
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from exemptions.private import PRIVATE_AUTO_HOURS, PRIVATE_PER_WEEK, is_seen_by_others
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.decision_log import decision as _log
from infrastructure.text import plain_text
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from infrastructure.outbox import DomainEvent, write_event
from notifications.queue import enqueue_in_transaction
from penalty_engine.models import FreezeReason

from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.exemptions")

__all__ = ["ExemptionService", "ExemptionDecision", "is_exemption_request", "is_hygiene_request", "is_partner_request", "PARTNER_HOURS",
           "get_partner_releases", "get_last_release", "get_partner_weekend", "set_partner_weekend", "in_partner_weekend", "HEALTH_MINUTES", "CATEGORIES", "get_declined_requests", "DURATIONS", "SAFETY_LINE", "get_exemption_openings", "get_uncaged_spans", "determine_health_cover_in_transaction", "RELEASE", "RELEASE_HOURS"]

CATEGORIES = {"family": "Family event", "social": "Social occasion", "work_school": "Work or school", "health": "Health", "travel": "Travel", "other": "Something else"}
# Hours; a longer absence is what a vacation is for. 3 and 12: live, 2026-11-13, "till evening" had to be 24. 8, 10, 48 and 120: owner,
# 2026-12-06 (D134, "more options for time between 6 and 12 hours", "Add 2 and 5 days"): two rows of five buttons, hours and days.
DURATIONS = (3, 6, 8, 10, 12, 24, 48, 72, 120, 168)
HYGIENE_WARN_BEFORE = timedelta(minutes=10)   # D214: the reminder before a hygiene opening ends
WARN_BEFORE = timedelta(minutes=15)           # D214: ... before an exemption or a release ends
EXTEND_REPLY_WINDOW = timedelta(minutes=30)  # D212: his reason for more time is his next message within this
EXTEND_MAX_HOURS = 168
UNJUDGED_LIMIT = timedelta(hours=1)          # a request the judge could not decide this long is closed, never as a decline: "ask again"
APPEAL_WINDOW = timedelta(hours=24)          # a new request this soon after a declined one is judged as an appeal
MAX_APPEALS = 1                              # owner, 2026-11-13: one appeal, and it must bring something new; after it, "Take it anyway"
APPEAL_REPLY_WINDOW = timedelta(minutes=30)  # D143 (owner, 2026-12-08: "Both within 30 minutes plus the button"): after a first decline,
                                             # his next message this soon (or after "Add a reason") is the appeal
ANYWAY_VALID = timedelta(hours=2)            # how long after the decline the "Take it anyway" button works
REASON_QUESTION = ("In a sentence or two: what is it, and why does the lock need to come off for it? I decide on that, the way a keyholder "
                   "would.")
PHOTO_FIRST = ("Your photo check-in comes first: send its picture in Chaster (it only has to be submitted, the vote doesn't have to be "
               "finished), then ask me for the exemption again. If it's for your health, it never waits: press the button.")
SAFETY_LINE = "If this is an urgent health or safety matter, you don't need this: do what keeps you safe, and it will never be held against you."

_REQUEST = re.compile(r"\b(exemption|exempt me|v[yý]jimk[auy]|v[yý]jimku)\b", re.IGNORECASE)
_HYGIENE = re.compile(r"\bhygiene (opening|break|release|unlock|time)\b|\bhygienick\w* (otevren\w*|prestavk\w*)\b|\botevr\w* .*\bhygien")
RELEASE = "release"                         # D159: `decided_by` of an authorised release that goes through the hygiene opening
RELEASE_HOURS = 2                           # owner, 2026-11-15/16: "2 hours to relock" after a release
UNCLEAR = "unclear:"                         # D159: `opening_outcome` prefix of an answer that may have opened the lock: looked up by reading
LOST_AFTER = timedelta(minutes=2)           # a claim without any outcome this old was cut off (the bot stopped mid-call): looked up as well
NOT_SENT = ("halted", "read_failed")        # `opening_outcome` when nothing was sent to Chaster at all: tried again every pass
SAID_MIN_WORDS = 8                          # owner, 2026-11-15: a request this long (with what came just before) already holds its reason
HEALTH_AUTO_HOURS = 24                      # owner, 2026-11-15: code approves a health exemption for at most this; longer or a renewal goes to the judge
HEALTH_MINUTES = 60                         # how long a health opening runs on Chaster's clock; nothing is judged against it
ALLOWANCE_WINDOW = timedelta(days=7)
CLAUDE_EXTEND_MAX = timedelta(days=3)             # D226: the most Claude adds past an exemption's current end in one go
CLAUDE_SHORTEN_NOTICE = timedelta(minutes=30)     # D225: a shortened exemption still leaves him this long to get home and relock
RELOCK_PICTURE_WITHIN = timedelta(minutes=30)     # owner, 2026-11-15: the relock picture is due within 30 minutes of relocking
RELOCK_PICTURE_GIVE_UP = timedelta(hours=6)       # an unreadable Chaster is not retried forever (unknown never counts)


# Owner, 2026-11-29: a release with a partner (philosophy 4.4). Code decides on his button: it opens when it can be paid (1 token, 2 during a
# Penalty Window, one advance allowed). Never judged, never limited beyond that; the partner is never asked about, mentioned or recorded.
PARTNER_HOURS = (3, 6, 12)
_PARTNER = re.compile(r"\b(partner (release|unlock|opening)|release (with|for) (my )?(partner|girlfriend|boyfriend|gf|bf|date)|"
                      r"unlock (with|for) (my )?(partner|girlfriend|boyfriend|date)|s (partner\w*|p[řr][íi]tel\w*|holk\w*|kluk\w*)|"
                      r"partnersk\w* (uvoln\w*|otev\w*))\b", re.IGNORECASE)


# D309 (live, 2026-12-26): "I used my release with my partner; it should count as my weekly time with them too" got no answer from the model.
_COUNTS = re.compile(r"\bcounts? (?:it |that |this )?(?:as|for|toward\w*)\b")
_THEIR_TIME = re.compile(r"\b(?:week(?:ly|end\w*)?|partner|free) (?:release|opening|unlock|time|one)\b|\btime with my (?:wife|husband|spouse|partner|girlfriend|boyfriend|fiancee?)\b")


def counts_as_partner_time(message: str) -> bool:
    """The wearer proposes that a release they had counts as the weekend's time with their partner."""
    if not isinstance(message, str) or len(message) > 1000:
        return False
    text = plain_text(message)
    return ("release" in text and _COUNTS.search(text) is not None and _THEIR_TIME.search(text) is not None
            and re.search(r"(?:\bnot|\bnever|n't)\b[^.?!]{0,15}\bcount|\bcounts? against\b", text) is None)


def is_partner_request(message: str) -> bool:
    """Deterministic, and it only offers buttons: the press commits."""
    return isinstance(message, str) and len(message) <= 300 and _PARTNER.search(message) is not None


def get_partner_releases(core: CoreDatabase, user_id: str, lo: str, hi: str) -> list[dict]:
    """Read-only: partner releases created in [lo, hi): created_at, hours, cost (0 for a free weekend one, D153)."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all(
            "SELECT created_at, hours, cost FROM partner_releases WHERE user_id = ? AND created_at >= ? AND created_at < ? "
            "UNION ALL SELECT created_at, hours, 0 AS cost FROM partner_free_releases WHERE user_id = ? AND created_at >= ? AND created_at < ? "
            "ORDER BY created_at", (user_id, lo, hi, user_id, lo, hi))]


# D153 (owner, 2026-12-09, for a wearer whose weekend with their partner "needs to be assured"); D166 (owner, 2026-12-10: "partner release (the one
# that is free) once a week on Saturday or Sunday and allowed for 3 hours"): with the switch on, ONE partner release of WEEKEND_HOURS between Saturday
# 00:00 and Sunday 23:59 local time costs nothing, also during a Penalty Window. Other releases stay earned. Off unless the owner turns it on
# (`py -m cli tenants partner-weekend`).
WEEKEND_DAYS = (5, 6)
WEEKEND_HOURS = 3
SAME_SELF_OPENING = timedelta(minutes=2)


def in_partner_weekend(local: datetime) -> bool:
    return local.weekday() in WEEKEND_DAYS


def weekend_start(local: datetime) -> datetime:
    """Saturday 00:00 of the weekend `local` lies in."""
    return (local - timedelta(days=local.weekday() - WEEKEND_DAYS[0])).replace(hour=0, minute=0, second=0, microsecond=0)


def set_partner_weekend(core: CoreDatabase, user_id: str, on: bool, now: datetime) -> None:
    """The owner's switch (CLI `tenants partner-weekend`); the only writer of partner_weekend."""
    def write(tx: Transaction, _s: object) -> None:
        tx.execute("INSERT INTO partner_weekend (user_id, is_on, changed_at) VALUES (?, ?, ?) "
                   "ON CONFLICT(user_id) DO UPDATE SET is_on = excluded.is_on, changed_at = excluded.changed_at", (user_id, int(on), _iso(now)))
        write_event(tx, DomainEvent(event_type="exemptions.partner_weekend_changed", source_module="exemptions", occurred_at=now,
                                    payload={"user_id": user_id, "is_on": on}))

    apply_transition(core, write=write)
    decision("exemptions", f"Free partner weekend turned {'on' if on else 'off'}.", user_id=user_id)


def get_opening_for_context(core: CoreDatabase, user_id: str, now: datetime, clock_text: Callable[[datetime], str]) -> dict | None:
    """D196 (live, 2026-12-12: during an exemption the model told him "you're still locked"; Chaster shows a lock opened for an exemption as
    locked): the cage is off for an approved exemption or hygiene break, until when, and whether its time is already over. Read-only."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT kind, decided_by, expires_at FROM wear_exemptions WHERE user_id = ? AND status = 'approved' AND opened_at IS NOT NULL "
                           "AND expires_at IS NOT NULL ORDER BY opened_at DESC LIMIT 1", (user_id,))
    if row is None:
        return None
    until = parse_iso(row["expires_at"])
    kind = _opening_kind(row)
    return {"kind": kind if kind in ("exemption", "release") else "hygiene", "until": clock_text(until), "overdue": now >= until}


def get_last_release(core: CoreDatabase, user_id: str, since: datetime) -> dict | None:
    """D329 (live, 2026-12-30: a release ran, and afterwards the model said there had been none and called it a rule break). The newest release or
    partner opening since `since`: when it opened, when the lock closed again (None: not known yet), and whether anything was opened after it. Read-only."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT kind, decided_by, opened_at, relocked_at FROM wear_exemptions WHERE user_id = ? AND opened_at IS NOT NULL "
                            "AND opened_at >= ? ORDER BY opened_at DESC", (user_id, _iso(since)))
    for i, row in enumerate(rows):
        if _opening_kind(row) == "release":
            return {"opened_at": parse_iso(row["opened_at"]), "relocked_at": parse_iso(row["relocked_at"]) if row["relocked_at"] else None, "newest": i == 0}
    return None


def _opening_kind(row) -> str:
    """D242 (live, 2026-12-19: during an earned release the model was told the cage was off "for an approved exemption", where coming counts):
    an earned release or a partner opening is stored as kind 'exemption' but is 'release' here; else 'exemption', 'hygiene' or 'hygiene_health'."""
    if row["decided_by"] in (RELEASE, "partner"):
        return "release"
    return row["kind"] or "exemption"


def get_partner_weekend(core: CoreDatabase, user_id: str) -> bool:
    """Read-only: whether the free partner weekend is on for this wearer."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT is_on FROM partner_weekend WHERE user_id = ?", (user_id,))
    return row is not None and bool(row["is_on"])


def gives_own_reason(message: str) -> bool:
    """Live, 2026-12-01: "Can I get a wear exemption for tomorrow? I have a PE class" carries its own reason; what he wrote before it (there,
    an unrelated confession) must not be read as the reason. True when a sentence besides the request itself has at least 3 words."""
    import re
    if not isinstance(message, str):
        return False
    sentences = [s for s in re.split(r"(?<=[.!?])\s+|\n+", message.strip()) if s.strip()]
    return any(len(s.split()) >= 3 and _REQUEST.search(s) is None for s in sentences)


# D212: asking for more time on a running exemption, in plain words ("Can I extend my exemption?", "I need another day", "12 more hours please")
_LONGER = re.compile(r"\b(?:extend\w*|extension|longer|more time|another (?:day|night|\d+ hours?|few hours|couple of (?:hours|days))"
                     r"|(?:\d+|a few|few|a couple of|couple of|one|two|three) more (?:hours?|days?|nights?)|more (?:hours|days)"
                     r"|(?:a|an|another|half a|\d+) (?:day|night|hours?|days) more)\b", re.IGNORECASE)
_NUMBERS = {"one": 1, "a": 1, "an": 1, "another": 1, "two": 2, "three": 3, "a couple of": 2, "couple of": 2, "a few": 3, "few": 3}


def is_extension_request(message: str) -> bool:
    """D212: deterministic; it only matters while an exemption of theirs is running. A request, not a remark ("I slept longer"): it extends,
    or it asks."""
    if not isinstance(message, str) or len(message) > 300 or _LONGER.search(message) is None:
        return False
    return re.search(r"\bextend", message, re.IGNORECASE) is not None or _ASKING.search(plain_text(message)) is not None


def _reason_besides(message: str) -> bool:
    """D212: a sentence of at least 3 words that is not the request for more time itself ("12 more hours please" is no reason)."""
    sentences = [x for x in re.split(r"(?<=[.!?])\s+|\n+", message.strip()) if x.strip()]
    return any(len(x.split()) >= 3 and not is_extension_request(x) and _REQUEST.search(x) is None for x in sentences)


def extra_hours(message: str | None) -> int | None:
    """D212: the extra time named in plain words, in hours (at most EXTEND_MAX_HOURS), or None when none is named."""
    if not isinstance(message, str):
        return None
    text = message.lower()
    if re.search(r"\bhalf a day\b", text):
        return 12
    found = re.search(r"\b(\d+|one|two|three|an|a|another|a couple of|couple of|a few|few)\s+(?:more\s+)?(hours?|days?|nights?)\b", text)
    if found is not None:
        count = int(found.group(1)) if found.group(1).isdigit() else _NUMBERS[found.group(1)]
        return max(1, min(EXTEND_MAX_HOURS, count * (1 if found.group(2).startswith("hour") else 24)))
    return None


def is_exemption_request(message: str) -> bool:
    """Deterministic, never a model's reading: the word itself opens the buttons, and a button is what commits to anything."""
    return isinstance(message, str) and len(message) <= 300 and _REQUEST.search(message) is not None


# Live, 2026-11-12: "You're not worried about me misusing the hygiene opening?" opened a new card. Only a request does now: a request word, or the
# phrase almost on its own ("hygiene opening", "hygiene break please").
_ASKING = re.compile(r"\b(can i|could i|may i|i need|i'd like|i would like|i want|give me|let me|please|request|need a|need an|open (it|my lock|me)|"
                     r"chci|potrebuj\w*|muzu|mohl\w* bych|prosim|otevri|dej mi|pust mi)\b")


# D198 (live, 2026-12-13: a question about how the hygiene opening works, and whether to ask first, got an offer to open it): a sentence
# that asks how it works, or whether they must ask, wants an answer (system/wearer_rules.py), not an opening.
_ABOUT = re.compile(r"(?:(?:sir|thank you|thanks|ok|okay|so|and|but|also|please|one question|quick question)\b\W*)*(?:could|can|would|will) you (?:please )?(?:remind me|explain|tell me how)\b"
                    r"|(?:(?:sir|thank you|thanks|ok|okay|so|and|but|also|please)\b\W*)*(?:remind me|explain|tell me how|how (?:does|do|will|would|is|are)\b|do i (?:need|have) to (?:ask|wait)\b"
                    r"|what (?:do|should|can) i do if\b)")


def is_hygiene_request(message: str) -> bool:
    """Deterministic, and it only offers buttons."""
    if not isinstance(message, str) or len(message) > 300:
        return False
    text = plain_text(message)
    found = _HYGIENE.search(text)
    if found is None:
        return False
    rest = re.sub(r"[^a-z ]+", " ", (text[:found.start()] + " " + text[found.end():])).split()
    if len(rest) <= 2:
        return True
    return any(_HYGIENE.search(said) is not None and _ASKING.search(said) is not None and _ABOUT.match(said.strip(" ,.!?")) is None
               for said in re.split(r"(?<=[.!?])\s+", text))


def release_to_partner(core: CoreDatabase, exemption_id: str, *, now: datetime, penalty_window: bool = False) -> datetime | None:
    """D201 (live, 2026-12-13: a wearer's surprise release opened while they were out; asked for their free weekend opening during it, they were told
    "You're out on your release right now", relocked within the 3 hours and got a late-relock finding): an opened release (`decided_by` RELEASE) becomes
    this weekend's free partner opening. It ends WEEKEND_HOURS after it opened (never earlier than before), and the release token it spent is given
    back. Also for one already over (Claude's `release-to-partner`). Returns its new end, or None when it is no such release or was converted already."""
    from release_engine.ledger import reverse_entry

    def write(tx: Transaction, _s: object) -> datetime | None:
        row = tx.fetch_one("SELECT user_id, opened_at, expires_at, decided_by FROM wear_exemptions WHERE id = ?", (exemption_id,))
        if row is None or row["decided_by"] != RELEASE or not row["opened_at"] or tx.fetch_one(
                "SELECT 1 FROM partner_free_releases WHERE exemption_id = ?", (exemption_id,)) is not None:
            return None
        ends = max(parse_iso(row["expires_at"]), parse_iso(row["opened_at"]) + timedelta(hours=WEEKEND_HOURS))
        tx.execute("UPDATE wear_exemptions SET expires_at = ?, hours = ? WHERE id = ?", (_iso(ends), WEEKEND_HOURS, exemption_id))
        if tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE id = ? AND end_reason = 'relocked_late' AND relocked_at <= ?", (exemption_id, _iso(ends))):
            tx.execute("UPDATE wear_exemptions SET end_reason = 'relocked_on_time' WHERE id = ?", (exemption_id,))
        tx.execute("INSERT INTO partner_free_releases (exemption_id, user_id, hours, in_penalty_window, created_at) VALUES (?, ?, ?, ?, ?)",
                   (exemption_id, row["user_id"], WEEKEND_HOURS, int(penalty_window), row["opened_at"]))
        spend = tx.fetch_one("SELECT id FROM token_ledger WHERE authorization_decision_id = ? AND entry_type = 'spend'", (exemption_id,))
        if spend is not None:
            reverse_entry(tx, original_entry_id=spend["id"], reason_code="release_became_free_partner_opening", now=now)
        write_event(tx, DomainEvent(event_type="exemptions.release_became_partner_opening", source_module="exemptions", occurred_at=now,
                                    payload={"exemption_id": exemption_id, "ends": _iso(ends), "token_back": spend is not None}))
        return ends

    ends = apply_transition(core, write=write)
    if ends is not None:
        decision("exemptions", "A release became the free weekend opening for time with a partner; its token is back.", exemption_id=exemption_id)
    return ends


class _CantPay(Exception):
    """A partner release that can't be paid: the transaction rolls back, nothing is opened."""


class ExemptionDecision(StrEnum):
    APPROVED = "approved"
    DECLINED = "declined"
    NOT_OWNER = "not_owner"
    NOT_PENDING = "not_pending"


class Opening(Protocol):
    lock_id: str
    def open_for(self, hours: float): ...
    def status(self, *, opened_at: datetime): ...
    def restore(self, saved: dict | None) -> bool: ...


class Penalties(Protocol):
    def get_active_or_frozen_penalty_window(self): ...
    def freeze(self, penalty_window_id: str, reason: FreezeReason, *, now: datetime, exemption_id: str | None = None, expires_at: datetime | None = None): ...
    def resume(self, penalty_window_id: str, reason: FreezeReason, *, now: datetime) -> None: ...


def _hours(value: int) -> str:
    return f"{value // 24} day{'s' if value >= 48 else ''}" if value >= 24 else f"{value} hours"


def _length_buttons(exemption_id: str, pick: int | None) -> tuple[ActionSpec, ...]:
    """D123: the length buttons; the judge's pick (if any) is the highlighted one."""
    return tuple(ActionSpec(action_id=f"exemption:h{hours}:{exemption_id}", label=_hours(hours), style="primary" if hours == pick else "secondary")
                 for hours in DURATIONS)


def _length(row) -> str:
    return f"{row['minutes']} minutes" if row["minutes"] else _hours(row["hours"])


def _span(row) -> timedelta:
    return timedelta(minutes=row["minutes"]) if row["minutes"] else timedelta(hours=row["hours"])


# Owner, 2026-12-05 ("A"): a school or work exemption of a day or less ends the same evening. Live, 4 Dec: a 24-hour PE exemption was
# relocked at 01:53 the next night, hours after he was home, and still counted "on time". He keeps the lockbox at home, so the day is
# unlocked in the morning and relocked when he is back: by WORK_SCHOOL_RELOCK_BY local time. Asked later than WORK_SCHOOL_MIN before
# that, the end is WORK_SCHOOL_MIN after the approval (an afternoon request is not a one-hour window). Longer requests (a trip) are
# the judge's, as before.
WORK_SCHOOL_RELOCK_BY = time(18, 0)
WORK_SCHOOL_MIN = timedelta(hours=3)


_HEALTH_LIKE = "(kind = 'hygiene_health' OR (kind = 'exemption' AND (category = 'health' OR decided_by = 'judge_health')))"
DECLINED_LOOKBACK = timedelta(hours=12)     # G5: a request declined this soon before a health claim is a fact the claim is reviewed on


def _freeze_reason(row) -> FreezeReason:
    """A partner release pauses a Penalty Window as partnered intimacy (philosophy 4.4), every other exemption as a wear exemption."""
    return FreezeReason.PARTNERED_INTIMACY_AUTHORIZATION if row["decided_by"] == "partner" else FreezeReason.TEMPORARY_WEAR_EXEMPTION


def _health_like(row) -> bool:
    return row["kind"] == "hygiene_health" or (row["kind"] == "exemption" and (row["category"] == "health" or row["decided_by"] == "judge_health"))


def _earns_on_time(row) -> bool:
    """Owner, 2026-12-03 ("any completed exemption wear should have the same benefits as a completed hygiene opening"): an exemption relocked
    on time earns the same hygiene Trust step. Not one he approved himself over a refusal (that is an incident, EXEMPTION_OVERRIDE), and not a
    health exemption (owner, 2026-12-03: "the health exemptions shouldnt count")."""
    return row["kind"] == "hygiene" or (row["kind"] == "exemption" and row["decided_by"] != "wearer_override" and not _health_like(row))


def _declined_in(tx: Transaction, user_id: str, lo: str, hi: str) -> list[str]:
    rows = tx.fetch_all("SELECT kind, category, decided_at FROM wear_exemptions WHERE user_id = ? AND status = 'declined' AND decided_by != 'unjudged' "
                        "AND decided_at >= ? AND decided_at < ? ORDER BY decided_at", (user_id, lo, hi))
    return [f"{'an extra hygiene opening' if r['kind'] == 'hygiene' else 'an exemption (' + CATEGORIES.get(r['category'] or '', 'something else') + ')'} "
            f"declined at {r['decided_at']}" for r in rows]


def get_declined_requests(core: CoreDatabase, user_id: str, lo: str, hi: str) -> list[str]:
    """Read-only (G5, owner 2026-11-15): the requests declined in [lo, hi), described for a claim review."""
    with core.transaction() as tx:
        return _declined_in(tx, user_id, lo, hi)


def get_health_uses(core: CoreDatabase, user_id: str, lo: str, hi: str) -> list[tuple[str, str]]:
    """Read-only (G2, owner 2026-11-15): (approved at, "opening" | "exemption") for health openings and health exemptions approved in [lo, hi)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT kind, COALESCE(decided_at, created_at) AS at FROM wear_exemptions WHERE user_id = ? AND status IN ('approved', 'ended') "
                            "AND (kind = 'hygiene_health' OR (kind = 'exemption' AND (category = 'health' OR decided_by = 'judge_health'))) "
                            "AND COALESCE(decided_at, created_at) >= ? AND COALESCE(decided_at, created_at) < ?", (user_id, lo, hi))
    return [(r["at"], "opening" if r["kind"] == "hygiene_health" else "exemption") for r in rows]


def determine_health_cover_in_transaction(tx, user_id: str, lo: str, hi: str) -> bool:
    """Read-only (D221): a health opening or health exemption, approved or ended, ran at some point in [lo, hi): from its decision (or
    request) until its relock, its end, or its expiry; one with none of these yet still runs. Lines never grow on such a day."""
    row = tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND status IN ('approved', 'ended') "
                       "AND (kind = 'hygiene_health' OR (kind = 'exemption' AND (category = 'health' OR decided_by = 'judge_health'))) "
                       "AND COALESCE(decided_at, created_at) < ? AND COALESCE(relocked_at, ended_at, expires_at, ?) >= ? LIMIT 1",
                       (user_id, hi, hi, lo))
    return row is not None



def get_uncaged_spans(core: CoreDatabase, user_id: str, lo: str, hi: str) -> list[tuple[str, str]]:
    """Read-only (D140, owner 2026-12-07: "Scale by caged hours"): (from, to) of each stretch in [lo, hi) the lock was open for an exemption,
    clipped to [lo, hi). Health exemptions and hygiene openings are left out (a health need never counts against him). Open until the relock,
    else until it ended; one neither relocked nor ended yet counts as open up to `hi`."""
    low, high = parse_iso(lo), parse_iso(hi)
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT opened_at, COALESCE(relocked_at, ended_at) AS relocked_at FROM wear_exemptions WHERE user_id = ? "
                            "AND kind = 'exemption' AND opened_at IS NOT NULL "
                            "AND COALESCE(category, '') != 'health' AND COALESCE(decided_by, '') != 'judge_health' AND opened_at >= ?",
                            (user_id, _iso(low - timedelta(days=8))))      # an exemption is at most 7 days
    out = []
    for r in rows:
        start, end = max(parse_iso(r["opened_at"]), low), min(parse_iso(r["relocked_at"]) if r["relocked_at"] else high, high)
        if start < end:
            out.append((_iso(start), _iso(end)))
    return out


def get_exemption_openings(core: CoreDatabase, since: str) -> list[str]:
    """Read-only (D139): when the bot opened (or claimed to open) the lock for an exemption since `since`, for the keyholder-action watch
    (infractions/keyholder_action.py). The claim is written just before the call; a halted try clears it, so `opened_at` is read too."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT opening_claimed_at AS a, opened_at AS b FROM wear_exemptions WHERE COALESCE(opening_claimed_at, opened_at) >= ?",
                            (since,))
    return sorted({t for r in rows for t in (r["a"], r["b"]) if t})

class ExemptionService:
    def __init__(self, db_path: str | Path | None = None, *, core: CoreDatabase | None = None, owner_user_id: str | None, penalties: Penalties, opening: Opening | None = None,
                 raise_overrun: Callable[[Transaction, dict, datetime, datetime], bool] | None = None, hygiene_allowance: Callable[[], tuple[int, int]] | None = None) -> None:
        """`opening`: None means no lock is configured, and an exemption pauses a window without opening anything. `raise_overrun(tx, row, relocked_at, now)` files a late relock as a
        signal, and returns False when it cannot; the keyholder then gets a plain note."""
        self._core = core if core is not None else CoreDatabase(Path(db_path))
        self._owner = owner_user_id.strip() if owner_user_id and owner_user_id.strip() else None
        self._penalties = penalties
        self._opening = opening
        self._raise_overrun = raise_overrun
        self._allowance = hygiene_allowance         # () -> (planned breaks a rolling week, minutes each); None means hygiene requests are not offered
        self._judge = None                          # exemptions.judge.ExemptionJudge: when set, requests are decided by it and never by a keyholder's button
        # Owner, 2026-11-15: the relock picture after a planned hygiene opening. relock_pictures(start, end) -> a verification picture in that
        # span? (None = Chaster unreadable); picture_required(relocked_at) -> was it required then?; raise_missing_picture(row, now) -> ask him.
        self.relock_pictures = None
        self.relock_words: Callable[[], str] = lambda: ""             # D299: how the program wants the lock closed (protocol/)
        self.release_words: Callable[[], str] = lambda: ""            # ... and opened and closed for a release
        self.picture_required = None
        self.raise_missing_picture = None
        # D159: without an owner in this database (another wearer's), `tell_owner(key, text)` reaches the person who holds the keyholder account.
        self.tell_owner: Callable[[str, str], None] | None = None
        self.release_relock: Callable[[], bool] | None = None          # D159: the wearer's "release relock" switch (features/), for open_release
        self.lines_open = None                      # (user_id) -> lines still owed (lines/service.py, owner 2026-11-14): planned hygiene waits for them
        # D234 (2026-12-17, decided by Claude on the merits of his request: the "all lines first" hold got no line written in 17 days and, with
        # lines growing (D221), could hold planned hygiene for weeks): one whole set finished since the last planned opening earns the next one.
        self.lines_set_since = None                 # (user_id, since ISO | None) -> bool; None: the old rule (all lines first)
        # Owner, 2026-11-13: the hygiene Trust domain. A planned opening relocked on time then emits `hygiene_opening.relocked_on_time`, which earns
        # hygiene Trust (it had no way up at all). None: no event.
        self.hygiene_trust_domain: str | None = None
        self.local_zone = None                      # tzinfo of the wearer's day; None: no same-evening end for school or work (D108)
        self.school_days: frozenset[int] = frozenset()   # D110: weekdays (Mon=0) a school exemption is approved by code; empty: never
        self.days_off = ()                          # D281: `date in days_off`: school holidays, no school exemption by itself then
        # G5 (owner, 2026-11-15): raise_claim(tx, row, ended_at, declined, now) -> bool reviews a health opening or health exemption afterwards
        # (infractions/health_claims.py decides whether a fact puts it in doubt). Never consulted before or during the opening. None: no review.
        self.raise_claim = None
        self._record_override = None                # (tx, row, now) -> bool: records "taken anyway" as a self-disclosed incident; None: not offered

    def set_override_signal(self, record_override: Callable[[Transaction, dict, datetime], bool]) -> None:
        """Owner, 2026-11-13: after a declined appeal the wearer may take it anyway, as an incident they disclose themselves. Built after this service."""
        self._record_override = record_override

    @property
    def opens_locks(self) -> bool:
        """False when no lock can be opened here at all: an exemption then only pauses a window."""
        return self._opening is not None

    @property
    def partner_possible(self) -> bool:
        return getattr(self, "partner_spend", None) is not None

    def get_allowance(self) -> tuple[int, int] | None:
        """Read-only (D159): (planned hygiene openings a week, minutes each) at their hygiene Trust now, or None when unknown."""
        try:
            return self._allowance() if self._allowance is not None else None
        except Exception:
            logger.exception("The hygiene allowance could not be read; it is left out.")
            return None

    def set_judge(self, judge) -> None:
        """Owner, 2026-11-13: the wearer is also the account that got the keyholder's button. The judge is built after this service."""
        self._judge = judge

    def set_overrun_signal(self, raise_overrun: Callable[[Transaction, dict, datetime, datetime], bool]) -> None:
        """The detectors are built after this service."""
        self._raise_overrun = raise_overrun

    # ------------------------------------------------------------------ the wearer

    # D257 (owner, 2026-12-20): `(user_id, now) -> bool`, a photo check-in waits for its picture. Set by the wiring.
    photo_waiting = None

    def _photo_first(self, user_id: str, now: datetime) -> bool:
        if self.photo_waiting is None:
            return False
        try:
            return bool(self.photo_waiting(user_id, now))
        except Exception:
            log_fallback(logger, "Whether a photo check-in waits could not be read; the exemption goes ahead.")
            return False

    def start(self, user_id: str, now: datetime, *, said: str | None = None) -> OutgoingMessage:
        """`said` (owner, 2026-11-15: "it asked me for the reason even though I gave it"): the request and what he wrote just before it. When it
        is a real sentence (SAID_MIN_WORDS), it becomes the reason and the judge decides right after the duration, without asking again."""
        said = " ".join(said.split())[:1500] if isinstance(said, str) and len(said.split()) >= SAID_MIN_WORDS else None
        # Owner, 2026-11-17: when what he already wrote is clearly a health need (decided in code, the judge's own health test), the category
        # buttons are skipped: it is filed as Health and he goes straight to how long.
        from infractions.judge import is_health_or_safety
        health = said is not None and is_health_or_safety(said)

        def write(tx: Transaction, _s: object) -> tuple[str, str | None]:
            row = tx.fetch_one("SELECT id, status FROM wear_exemptions WHERE user_id = ? AND status IN ('requested', 'approved')", (user_id,))
            if row is not None:
                return row["status"], row["id"]
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (user_id,))     # an abandoned draft holds nothing
            new_id = str(uuid4())
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, reason, category) VALUES (?, ?, 'draft', ?, ?, ?)",
                       (new_id, user_id, _iso(now), said, "health" if health else None))
            return "draft", new_id

        status, ident = apply_transition(self._core, write=write)
        if status == "requested":
            return OutgoingMessage(text=f"Your exemption request is {'still being decided' if self._judge is not None else 'with your keyholder'}. {SAFETY_LINE}")
        if status == "approved":
            return self._running_card(ident)
        if health:
            decision("exemptions", "Exemption asked for with a clear health reason: the category is Health without asking.", exemption_id=ident)
            pick = self._pick(ident, "health", said, now)
            return OutgoingMessage(text=f"That's a health need, so no need to pick what it's for. How long do you need?{self._pick_line(pick)} "
                                        f"{SAFETY_LINE}", actions=_length_buttons(ident, pick))
        if status == "draft" and self._photo_first(user_id, now):
            # D257 (owner, 2026-12-20: "it should want me to do it before that ... it only recognises it's in the vote and the vote doesn't
            # have to be finished"): an exemption would skip the open photo check-in, so the picture comes first. Never for health.
            decision("exemptions", "An exemption waits for the open photo check-in's picture.", exemption_id=ident)
            return OutgoingMessage(text=PHOTO_FIRST, actions=(ActionSpec(action_id=f"exemption:cat_health:{ident}", label="It's for my health"),))
        ask = "Of course. Pick what it's for and how long; I'll go by what you already told me." if said else "Of course. What is it for?"
        return OutgoingMessage(text=f"{ask} {SAFETY_LINE}",
                               actions=tuple(ActionSpec(action_id=f"exemption:cat_{code}:{ident}", label=label) for code, label in CATEGORIES.items()))

    # ------------------------------------------------------------------ a release with a partner (owner, 2026-11-29)

    # (tx, user_id, cost, exemption_id, now) -> the spend's ledger id, or None when it can't be paid; set by the wiring (release_engine/partner.py)
    partner_spend = None

    def partner_free(self, user_id: str, now: datetime) -> bool:
        """D153, D166: their free partner release is on, it is the weekend in their own time zone, and this weekend's one is not used yet."""
        return self._weekend(user_id, now) == "free"

    def _count_release(self, user_id: str, now: datetime) -> str | None:
        """D309: this weekend's latest opened release becomes the free partner opening (D201), its token comes back; the text for them, or None."""
        if self._weekend(user_id, now) != "free":
            return None
        start = _iso(weekend_start(now.astimezone(self.local_zone)).astimezone(timezone.utc))
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT id, status FROM wear_exemptions WHERE user_id = ? AND decided_by = ? AND opened_at >= ? ORDER BY opened_at DESC LIMIT 1",
                               (user_id, RELEASE, start))
        ends = None if row is None else release_to_partner(self._core, row["id"], now=now)
        if ends is None:
            return None
        until = f" Relock in Chaster by {ends.astimezone(self.local_zone):%H:%M}." if row["status"] == "approved" and ends > now else ""
        return ("Then it counts as this weekend's free time with your partner, and you don't pay for it twice: the release token you spent on it is back. "
                f"The next free one is next weekend.{until}")

    def count_as_partner(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        said = self._count_release(user_id, now) if counts_as_partner_time(text) else None
        return None if said is None else OutgoingMessage(text=said)

    def count_missed(self, user_id: str, texts: list[str], now: datetime) -> bool:
        """The same for a message the model answered instead; told in a notice, once by itself (a release is converted once)."""
        said = self._count_release(user_id, now) if any(counts_as_partner_time(t) for t in texts) else None
        if said is None:
            return False
        apply_transition(self._core, write=lambda tx, _s: enqueue_in_transaction(
            tx, user_id=user_id, kind="settings", dedupe_key=f"exemption:counted:{now.date()}", now=now,
            text=f"About your release and your time with your partner: you asked whether it can count as both. {said}"))
        return True

    def _weekend(self, user_id: str, now: datetime) -> str | None:
        """"free", "used" (this weekend's free one was taken), or None on any other day or without the switch. One that never opened the lock
        is not used up."""
        if self.local_zone is None:
            return None
        try:
            here = now.astimezone(self.local_zone)
            if not get_partner_weekend(self._core, user_id) or not in_partner_weekend(here):
                return None
            with self._core.transaction() as tx:
                used = tx.fetch_one("SELECT COUNT(*) AS n FROM partner_free_releases f JOIN wear_exemptions e ON e.id = f.exemption_id WHERE f.user_id = ? AND f.created_at >= ? "
                                    "AND (? OR e.opened_at IS NOT NULL OR e.status = 'approved')",
                                    (user_id, _iso(weekend_start(here).astimezone(timezone.utc)), self._opening is None))["n"]
        except Exception:
            logger.exception("Could not read the free partner weekend; the release is paid as usual.")
            return None
        return "used" if used else "free"

    def weekend_opens_at(self, user_id: str, now: datetime) -> datetime | None:
        """D167: from when the wearer may open the lock themselves: Saturday 00:00 in their time, of this weekend while its free release is unused, else
        of the next. None without the switch or their time zone."""
        if self.local_zone is None or not get_partner_weekend(self._core, user_id):
            return None
        here = now.astimezone(self.local_zone)
        start = weekend_start(here) if in_partner_weekend(here) else (here + timedelta(days=(WEEKEND_DAYS[0] - here.weekday()) % 7)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        return (start + timedelta(days=7) if self._weekend(user_id, now) == "used" else start).astimezone(timezone.utc)

    def last_opening(self, lock_id: str) -> datetime | None:
        """Read-only (D167): when this lock was last opened for anything this service knows."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT MAX(opened_at) AS at FROM wear_exemptions WHERE opening_lock_id = ? AND opened_at IS NOT NULL", (lock_id,))
        return parse_iso(row["at"]) if row is not None and row["at"] else None

    def adopt_self_opening(self, user_id: str, lock_id: str, opened: datetime, now: datetime) -> bool:
        """D167: the wearer opened the lock themselves in Chaster on the weekend, as agreed: it becomes this weekend's free partner release, followed like
        one the bot opened (the relock, the Penalty Window's pause). False when it is no such opening (known already, another day, or the free one is
        used): then the hygiene watch asks about it as before."""
        if self._opening is None or self.partner_spend is None or opened > now or self._weekend(user_id, opened) != "free":
            return False
        new_id, window = str(uuid4()), self._penalties.get_active_or_frozen_penalty_window()
        ends, lo, hi = opened + timedelta(hours=WEEKEND_HOURS), _iso(opened - SAME_SELF_OPENING), _iso(opened + SAME_SELF_OPENING)
        clock = opened.astimezone(self.local_zone).strftime("%A %H:%M")

        def write(tx: Transaction, _s: object) -> bool:
            if (tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE (opening_lock_id = ? AND opened_at >= ? AND opened_at <= ?) OR (user_id = ? AND status = 'approved')",
                             (lock_id, lo, hi, user_id)) is not None
                    or tx.fetch_one("SELECT 1 FROM hygiene_openings WHERE lock_id = ? AND opened_at >= ? AND opened_at <= ?", (lock_id, lo, hi)) is not None):
                return False
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, requested_at, decided_at, decided_by, expires_at, hours, category, kind, opening_claimed_at, "
                       "opened_at, opening_outcome, opening_lock_id) VALUES (?, ?, 'approved', ?, ?, ?, 'partner', ?, ?, 'other', 'exemption', ?, ?, 'opened_by_wearer', ?)",
                       (new_id, user_id, _iso(opened), _iso(opened), _iso(opened), _iso(ends), WEEKEND_HOURS, _iso(opened), _iso(opened), lock_id))
            tx.execute("INSERT INTO partner_free_releases (exemption_id, user_id, hours, in_penalty_window, created_at) VALUES (?, ?, ?, ?, ?)",
                       (new_id, user_id, WEEKEND_HOURS, int(window is not None), _iso(opened)))
            write_event(tx, DomainEvent(event_type="exemptions.partner_release_approved", source_module="exemptions", occurred_at=now,
                                        payload={"exemption_id": new_id, "hours": WEEKEND_HOURS, "cost": 0, "in_penalty_window": window is not None, "free_weekend": True,
                                                 "opened_by_wearer": True}))
            left = f" Relock in Chaster before {ends.astimezone(self.local_zone):%H:%M}." if ends > now else ""
            enqueue_in_transaction(tx, user_id=user_id, kind="exemption_decision", dedupe_key=f"exemption:self_opened:{new_id}", now=now, immediate=True,
                                   text=f"You opened your lock yourself on {clock}, as agreed. That was this weekend's free release.{left}",
                                   actions=self._back_button(new_id) if ends > now else ())
            return True

        done = bool(apply_transition(self._core, write=write))
        if done:
            decision("exemptions", "The wearer opened the lock themselves on the weekend: their free partner release.", exemption_id=new_id, lock_id=lock_id, opened_at=_iso(opened))
        return done

    def start_partner(self, user_id: str, now: datetime) -> OutgoingMessage:
        if self.partner_spend is None:
            return OutgoingMessage(text="Releases with a partner aren't set up here.")
        running = self.in_force(user_id)
        if running is not None and self._weekend(user_id, now) == "free":
            ends = release_to_partner(self._core, running, now=now, penalty_window=self._penalties.get_active_or_frozen_penalty_window() is not None)
            if ends is not None:                    # D201: their release is open and this weekend's free opening isn't used: it becomes that one
                clock = ends.astimezone(self.local_zone).strftime("%H:%M") if self.local_zone is not None else _iso(ends)
                return OutgoingMessage(text=(f"This opening is now your free weekend opening for time with your partner: {_hours(WEEKEND_HOURS)} from when it opened, "
                                             f"so relock in Chaster by {clock}. Your release token is back. If Chaster's own timer shows less, my time counts."),
                                       actions=self._back_button(running))
        if running is not None:
            return self._running_card(running)
        weekend = self._weekend(user_id, now)
        if weekend == "free":                       # D166: one length, so one button opens it
            return OutgoingMessage(
                text=(f"Your release with your partner: it's the weekend, so this one is free. I open your lock for {_hours(WEEKEND_HOURS)} as soon as you press the button, "
                      "so press it when it's time. Relock in Chaster before the time is up."),
                actions=(ActionSpec(action_id=f"exemption:p{WEEKEND_HOURS}:new", label=f"Open for {_hours(WEEKEND_HOURS)}", style="primary"),))
        paid = ("You've had this weekend's free one, so this one is paid" if weekend == "used" else "It's paid") + " from your releases, and an advance is possible once."
        return OutgoingMessage(
            text=(f"A release with your partner: pick how long the lock opens. {paid} "
                  "A Penalty Window, if there is one, pauses meanwhile. Relock in Chaster before the time is up."),
            actions=tuple(ActionSpec(action_id=f"exemption:p{h}:new", label=_hours(h)) for h in PARTNER_HOURS))

    def press_partner(self, user_id: str, hours: int, now: datetime) -> OutgoingMessage:
        if hours not in PARTNER_HOURS or self.partner_spend is None:
            return OutgoingMessage(text="That isn't one of the options.")
        window = self._penalties.get_active_or_frozen_penalty_window()
        from release_engine.partner import partner_cost
        free = self.partner_free(user_id, now)
        if free and hours != WEEKEND_HOURS and self.in_force(user_id) is None:
            return self.start_partner(user_id, now)          # an old card with another length: never paid by accident while a free one is there
        cost = 0 if free else partner_cost(window is not None)
        new_id = str(uuid4())

        def write(tx: Transaction, _s: object) -> str:
            row = tx.fetch_one("SELECT id FROM wear_exemptions WHERE user_id = ? AND status IN ('requested', 'approved')", (user_id,))
            if row is not None:
                return "running:" + row["id"]
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (user_id,))
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, requested_at, decided_at, decided_by, expires_at, hours, category, kind) "
                       "VALUES (?, ?, 'approved', ?, ?, ?, 'partner', ?, ?, 'other', 'exemption')",
                       (new_id, user_id, _iso(now), _iso(now), _iso(now), _iso(now + timedelta(hours=hours)), hours))
            if free:                                # D153: their weekend, nothing is spent
                tx.execute("INSERT INTO partner_free_releases (exemption_id, user_id, hours, in_penalty_window, created_at) VALUES (?, ?, ?, ?, ?)",
                           (new_id, user_id, hours, int(window is not None), _iso(now)))
            else:
                spend = self.partner_spend(tx, user_id, cost, new_id, now)
                if spend is None:
                    raise _CantPay()
                tx.execute("INSERT INTO partner_releases (exemption_id, user_id, hours, cost, in_penalty_window, spend_entry_id, created_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)", (new_id, user_id, hours, cost, int(window is not None), spend, _iso(now)))
            write_event(tx, DomainEvent(event_type="exemptions.partner_release_approved", source_module="exemptions", occurred_at=now,
                                        payload={"exemption_id": new_id, "hours": hours, "cost": cost, "in_penalty_window": window is not None,
                                                 "free_weekend": free}))
            return "ok"

        try:
            outcome = apply_transition(self._core, write=write)
        except _CantPay:
            decision("exemptions", "A partner release could not be paid (a token is already owed).", cost=cost)
            return OutgoingMessage(text="Not possible right now: you already owe a token. The next ones you earn pay it back first.")
        if outcome.startswith("running:"):
            return self._running_card(outcome.split(":", 1)[1])
        decision("exemptions", "Partner release approved by code (" + ("free weekend" if free else "paid") + ").", exemption_id=new_id, hours=hours,
                 cost=cost, in_penalty_window=window is not None)
        self.tick(now)
        with self._core.transaction() as tx:
            current = tx.fetch_one("SELECT opened_at FROM wear_exemptions WHERE id = ?", (new_id,))
        if self._opening is not None and current["opened_at"] is None:
            return OutgoingMessage(text="Approved, but I couldn't open it just now. You'll get a message as soon as I know more.",
                                   actions=self._back_button(new_id))
        return OutgoingMessage(text=(f"Approved for {_hours(hours)}. I'm opening your lock now: the combination appears in Chaster. Enjoy. "
                                     f"Relock in Chaster within {_hours(hours)} and press the button when you're back."),
                               actions=self._back_button(new_id))

    def start_hygiene(self, user_id: str, now: datetime) -> OutgoingMessage | None:
        """Asking for a hygiene opening. Only offers buttons: nothing opens until one is pressed."""
        if self._allowance is None or self._opening is None:
            return None
        breaks, minutes = self._allowance()
        within = self._planned_this_week(user_id, now) < breaks

        def write(tx: Transaction, _s: object) -> tuple[str, str | None]:
            row = tx.fetch_one("SELECT id, status FROM wear_exemptions WHERE user_id = ? AND status IN ('requested', 'approved')", (user_id,))
            if row is not None:
                return row["status"], row["id"]
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (user_id,))
            new_id = str(uuid4())
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, minutes) VALUES (?, ?, 'draft', ?, 'hygiene', ?)", (new_id, user_id, _iso(now), minutes))
            return "draft", new_id

        status, ident = apply_transition(self._core, write=write)
        if status == "draft":
            decision("exemptions", "Hygiene opening asked for: " + ("offered within this week's allowance." if within else "this week's allowance is used up."),
                     exemption_id=ident, minutes=minutes, planned_breaks_allowed=breaks)
        if status == "requested":
            return OutgoingMessage(text=f"Your earlier request is still with your keyholder. {SAFETY_LINE}")
        if status == "approved":
            return self._running_card(ident)
        health = ActionSpec(action_id=f"exemption:hhealth:{ident}", label="It's a health need", style="success")
        cancel = ActionSpec(action_id=f"exemption:hcancel:{ident}", label="Not now")
        owed = self._lines_owed(user_id)
        if owed:
            decision("exemptions", "Planned hygiene opening held: lines are still owed.", exemption_id=ident, lines_owed=owed)
            return OutgoingMessage(text=self._lines_first(owed), actions=(health, cancel))
        if within:
            # Owner, 2026-11-29 ("I would need longer hygiene opening to trim myself"): a double opening, twice as long, uses two of the week's breaks.
            double = ((ActionSpec(action_id=f"exemption:hdouble:{ident}", label=f"Double: {2 * minutes} min (uses 2 breaks)"),)
                      if self._planned_this_week(user_id, now) + 2 <= breaks else ())
            return OutgoingMessage(text=f"You can have a {minutes}-minute hygiene opening now. The combination appears in Chaster, not here. A health need never counts against anything.",
                                   actions=(ActionSpec(action_id=f"exemption:hopen:{ident}", label="Open it", style="primary"), *double, health, cancel))
        if self._judge is not None:
            return OutgoingMessage(text="You've used this week's planned breaks, so another one needs a good reason. A health need is different: it never counts against anything.",
                                   actions=(ActionSpec(action_id=f"exemption:hask:{ident}", label="Ask for an extra one", style="primary"), health, cancel))
        return OutgoingMessage(text="You've used this week's planned breaks, so another one needs your keyholder. A health need is different: it never counts against anything.",
                               actions=(ActionSpec(action_id=f"exemption:hask:{ident}", label="Ask my keyholder", style="primary"), health, cancel))

    def _lines_first(self, owed: int) -> str:
        if self.lines_set_since is not None:                                # D234
            return f"Lines first: {owed} owed. One whole set finished earns your next planned opening. A health need never waits for them."
        return f"Finish your lines first: {owed} to go. A health need never waits for them."

    def _lines_owed(self, user_id: str) -> int:
        """Lines still owed that hold a planned opening; 0 when lines are not wired or cannot be read (a read failure never blocks hygiene),
        and 0 when a whole set was finished since the last planned opening (D234: each set earns the next one)."""
        if self.lines_open is None:
            return 0
        try:
            owed = int(self.lines_open(user_id))
            if owed and self.lines_set_since is not None:
                with self._core.transaction() as tx:
                    last = tx.fetch_one("SELECT MAX(opened_at) AS at FROM wear_exemptions WHERE user_id = ? AND kind = 'hygiene' AND opened_at IS NOT NULL",
                                        (user_id,))
                if self.lines_set_since(user_id, last["at"] if last else None):
                    return 0
            return owed
        except Exception:
            logger.exception("Could not read the owed lines; hygiene is not held.")
            return 0

    def press_hygiene(self, user_id: str, exemption_id: str, action: str, now: datetime) -> OutgoingMessage:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND user_id = ? AND status = 'draft' AND kind = 'hygiene'", (exemption_id, user_id))
        if row is None:
            return self._no_longer_open(user_id, exemption_id, it="it")
        if action == "hcancel":
            def drop(tx: Transaction, _s: object) -> None:
                tx.execute("DELETE FROM wear_exemptions WHERE id = ? AND status = 'draft'", (exemption_id,))

            apply_transition(self._core, write=drop)
            decision("exemptions", "Hygiene opening declined by the wearer; nothing was opened.", exemption_id=exemption_id)
            return OutgoingMessage(text="Okay, nothing was opened.")
        if action in ("hopen", "hask", "hdouble") and self._lines_owed(user_id):
            return OutgoingMessage(text=self._lines_first(self._lines_owed(user_id)))
        if action == "hask" or (action == "hopen" and self._planned_this_week(user_id, now) >= self._allowance()[0]):
            if self._judge is not None:
                def ask(tx: Transaction, _s: object) -> None:
                    tx.execute("UPDATE wear_exemptions SET reason_asked_at = ? WHERE id = ? AND status = 'draft'", (_iso(now), exemption_id))

                apply_transition(self._core, write=ask)
                decision("exemptions", "Extra hygiene opening asked for: waiting for the wearer's reason.", exemption_id=exemption_id)
                return OutgoingMessage(text="You've had this week's planned breaks. Why do you need another one now? I decide on that.")
            return self._ask_keyholder(row, now)
        double = action == "hdouble"
        if double and self._planned_this_week(user_id, now) + 2 > self._allowance()[0]:
            return OutgoingMessage(text="Not enough breaks left this week for a double one. A single one is still possible.",
                                   actions=(ActionSpec(action_id=f"exemption:hopen:{exemption_id}", label="Open it", style="primary"),))
        health = action == "hhealth"
        minutes = HEALTH_MINUTES if health else row["minutes"] * (2 if double else 1)

        def approve(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE wear_exemptions SET status = 'approved', kind = ?, minutes = ?, requested_at = ?, decided_at = ?, decided_by = ?, expires_at = ? WHERE id = ?",
                       ("hygiene_health" if health else "hygiene", minutes, _iso(now), _iso(now), "wearer_health" if health else ("allowance_double" if double else "allowance"), _iso(now + timedelta(minutes=minutes)), exemption_id))

        apply_transition(self._core, write=approve)
        decision("exemptions", "Health opening approved (a health need never counts against anything)." if health else "Hygiene opening approved by the allowance.",
                 exemption_id=exemption_id, minutes=minutes, until=_iso(now + timedelta(minutes=minutes)))
        self.tick(now)
        with self._core.transaction() as tx:
            current = tx.fetch_one("SELECT opened_at, opening_outcome FROM wear_exemptions WHERE id = ?", (exemption_id,))
        if current["opened_at"] is None:
            return OutgoingMessage(text="I couldn't open it just now. You'll get a message as soon as I know more." + (f" {SAFETY_LINE}" if health else ""))
        text = "Opening your lock now: the combination appears in Chaster. Take the time you need, then relock there and press the button."
        return OutgoingMessage(text=text if health else f"Opening your lock now for {minutes} minutes: the combination appears in Chaster. When you're done, relock there and press the button.{self.relock_words()}",
                               actions=self._back_button(exemption_id))

    def _no_longer_open(self, user_id: str, exemption_id: str, *, it: str = "one") -> OutgoingMessage:
        """Live, 2026-12-04 05:30: a second tap on "1 day", a second after the first had approved the exemption, was told "That request is
        no longer open. Just ask again", as if nothing had happened. A request of his own that moved on says where it stands; anyone
        else's card, and a draft, keep the plain answer (nothing about another person's request is told)."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT status, kind FROM wear_exemptions WHERE id = ? AND user_id = ?", (exemption_id, user_id))
        what = "opening" if row is not None and str(row["kind"]).startswith("hygiene") else "exemption"
        known = {"approved": f"Already done: that {what} is approved.",
                 "ended": f"Already done: that {what} is over.",
                 "requested": "Already sent: that request is waiting for its decision.",
                 "declined": "That request was already decided: declined."}
        text = known.get(row["status"]) if row is not None else None
        return OutgoingMessage(text=text or f"That request is no longer open. Just ask again if you still need {it}.")

    def choose_category(self, user_id: str, exemption_id: str, code: str, now: datetime) -> OutgoingMessage:
        if code not in CATEGORIES:
            return OutgoingMessage(text="That isn't one of the options.")

        def write(tx: Transaction, _s: object) -> str | None:
            """The reason so far ("" when none), or None when the request is no longer open."""
            if tx.execute("UPDATE wear_exemptions SET category = ? WHERE id = ? AND user_id = ? AND status = 'draft'", (code, exemption_id, user_id)).rowcount != 1:
                return None
            row = tx.fetch_one("SELECT reason FROM wear_exemptions WHERE id = ?", (exemption_id,))
            if self._judge is not None and not row["reason"]:
                tx.execute("UPDATE wear_exemptions SET reason_asked_at = ? WHERE id = ?", (_iso(now), exemption_id))
            return row["reason"] or ""

        reason = apply_transition(self._core, write=write)
        if reason is None:
            return self._no_longer_open(user_id, exemption_id)
        if self._judge is not None and not reason:
            # D123 (owner, 2026-12-05, "Reason first"): the judge needs the reason to suggest a length, so it is asked before the length.
            decision("exemptions", "Exemption asked for: the reason comes before the length.", exemption_id=exemption_id)
            return OutgoingMessage(text=REASON_QUESTION)
        pick = self._pick(exemption_id, code, reason, now)
        return OutgoingMessage(text=f"How long do you need?{self._pick_line(pick)}", actions=_length_buttons(exemption_id, pick))

    def choose_hours(self, user_id: str, exemption_id: str, hours: int, now: datetime) -> OutgoingMessage:
        if hours not in DURATIONS:
            return OutgoingMessage(text="That isn't one of the options.")

        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT category, reason FROM wear_exemptions WHERE id = ? AND user_id = ? AND status = 'draft' AND category IS NOT NULL",
                               (exemption_id, user_id))
            if row is None:
                return False
            if self._judge is not None and row["reason"]:
                tx.execute("UPDATE wear_exemptions SET hours = ?, reason_asked_at = ?, status = 'requested', requested_at = ? WHERE id = ?",
                           (hours, _iso(now), _iso(now), exemption_id))
                return "judge"
            if self._judge is not None:
                tx.execute("UPDATE wear_exemptions SET hours = ?, reason_asked_at = ? WHERE id = ?", (hours, _iso(now), exemption_id))
                return True
            tx.execute("UPDATE wear_exemptions SET hours = ?, status = 'requested', requested_at = ? WHERE id = ?", (hours, _iso(now), exemption_id))
            if self._owner:
                enqueue_in_transaction(
                    tx, user_id=self._owner, kind="exemption_request", dedupe_key=f"exemption:request:{exemption_id}", now=now, immediate=True,
                    text=f"Exemption request: {CATEGORIES[row['category']]}, {_hours(hours)}. Decide on what it's for, and nothing else.",
                    actions=(ActionSpec(action_id=f"exemption:approve:{exemption_id}", label="Approve", style="success"),
                             ActionSpec(action_id=f"exemption:decline:{exemption_id}", label="Decline", style="secondary")))
            return True

        outcome = apply_transition(self._core, write=write)
        if not outcome:
            return self._no_longer_open(user_id, exemption_id)
        if outcome == "judge":
            decision("exemptions", "Exemption asked for with the reason he already gave: judged now.", exemption_id=exemption_id, hours=hours)
            text_out, actions = self._rule(exemption_id, now)
            return OutgoingMessage(text=text_out, actions=actions)
        if self._judge is not None:
            decision("exemptions", "Exemption asked for: waiting for the wearer's reason.", exemption_id=exemption_id, hours=hours)
            return OutgoingMessage(text=REASON_QUESTION)
        return OutgoingMessage(text=f"Sent to your keyholder. I'll tell you as soon as they answer. {SAFETY_LINE}")

    # ------------------------------------------------------------------ the judge (owner, 2026-11-13)

    def awaiting_reason(self, user_id: str) -> bool:
        if self._judge is None:
            return False
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND ((status = 'draft' AND reason_asked_at IS NOT NULL) "
                                "OR (status = 'approved' AND extend_asked_at IS NOT NULL))",
                                (user_id,)) is not None          # an expired appeal draft or extension is dropped by give_reason, which knows the time

    @staticmethod
    def _appeal_expired(row, now: datetime) -> bool:
        """D143: an appeal draft takes his next message only within APPEAL_REPLY_WINDOW of the decline (or of pressing "Add a reason")."""
        return bool(row["appeal_of"]) and row["follow_up"] is None and now - parse_iso(row["reason_asked_at"]) > APPEAL_REPLY_WINDOW

    def give_reason(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """The wearer's next message after the reason question (or the follow-up question) is the reason. Then the judge decides."""
        if self._judge is None or not isinstance(text, str) or not text.strip():
            return None
        words = text.strip()[:1500]

        def write(tx: Transaction, _s: object) -> str | None:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE user_id = ? AND status = 'draft' AND reason_asked_at IS NOT NULL", (user_id,))
            if row is None:
                return None
            if self._appeal_expired(row, now):                  # D143: too late to be the appeal; the message is handled as usual
                tx.execute("DELETE FROM wear_exemptions WHERE id = ? AND status = 'draft'", (row["id"],))
                return None
            if row["appeal_of"] and row["follow_up"] is None:
                tx.execute("UPDATE wear_exemptions SET reason = ?, status = 'requested', requested_at = ? WHERE id = ?", (words, _iso(now), row["id"]))
                return ("rule", row["id"], None, None)
            reason = words if row["follow_up"] is None else f"{row['reason'] or ''}\n---\n{words}"
            if row["hours"] is None and row["minutes"] is None and row["kind"] == "exemption":
                # D123, "Reason first": the reason is kept and the length comes next (its press sends it to the judge).
                tx.execute("UPDATE wear_exemptions SET reason = ?, reason_asked_at = NULL WHERE id = ?", (reason, row["id"]))
                return ("length", row["id"], row["category"], reason)
            tx.execute("UPDATE wear_exemptions SET reason = ?, status = 'requested', requested_at = ? WHERE id = ?", (reason, _iso(now), row["id"]))
            return ("rule", row["id"], None, None)

        step = apply_transition(self._core, write=write)
        if step is None:
            with self._core.transaction() as tx:                 # D212: the reason for more time on a running exemption
                extension = self._extension_waiting(tx, user_id, now)
            if extension is None:
                apply_transition(self._core, write=lambda tx, _s: tx.execute(
                    "UPDATE wear_exemptions SET extend_hours = NULL, extend_asked_at = NULL, extend_reason = NULL, extend_follow_up = NULL WHERE user_id = ? AND extend_asked_at IS NOT NULL", (user_id,)))
                return None
            return self._rule_extension(extension, words, now)
        what, ident, category, reason = step
        if what == "length":
            pick = self._pick(ident, category, reason, now)
            return OutgoingMessage(text=f"How long do you need?{self._pick_line(pick)}", actions=_length_buttons(ident, pick))
        text_out, actions = self._rule(ident, now)
        return OutgoingMessage(text=text_out, actions=actions)

    def _pick(self, exemption_id: str, category: str | None, reason: str | None, now: datetime) -> int | None:
        """D123: the judge's suggested length for the buttons, or None. Never a ruling: any length can be pressed. A health or safety need
        gets plain buttons at once: it never waits for a model."""
        from infractions.judge import is_health_or_safety
        if self._judge is None or not reason or not hasattr(self._judge, "suggest_hours") or category == "health" or is_health_or_safety(reason):
            return None
        try:
            pick = self._judge.suggest_hours(what=f"an exemption ({CATEGORIES.get(category or '', 'something else')})", reason=reason, options=DURATIONS)
        except Exception:
            logger.exception("The judge's length suggestion failed; the buttons stay plain.")
            return None
        if pick is not None:
            decision("exemptions", "The judge suggested a length (only highlighted; any length can be pressed).", exemption_id=exemption_id, hours=pick)
        return pick

    @staticmethod
    def _pick_line(pick: int | None) -> str:
        return f" From what you told me, I'd say {_hours(pick)} (highlighted); pick what you need." if pick is not None else ""

    def void_decline(self, exemption_id: str, *, reason: str, now: datetime) -> bool:
        """Owner, 2026-12-01 (claude_ops `exemption-void`): a judge's decline that rested on a system error (live: a confession glued onto the
        request as its reason) stops counting as an earlier decline, so the next request is judged fresh, not as an appeal. The row stays,
        marked; nothing is approved by this."""
        note = f" [voided by Claude: {(reason or '').strip()[:200]}]"

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET decided_by = 'judge_voided', verdict_reason = COALESCE(verdict_reason, '') || ? "
                              "WHERE id = ? AND status = 'declined' AND decided_by = 'judge'", (note, exemption_id)).rowcount == 1
            if done:
                write_event(tx, DomainEvent(event_type="exemptions.decline_voided", source_module="exemptions", occurred_at=now,
                                            payload={"exemption_id": exemption_id, "reason": reason}))
            return done

        return bool(apply_transition(self._core, write=write))

    def _declined_lately(self, row, now: datetime) -> list[str]:
        """The reasons of this wearer's requests the judge declined in the last day, oldest first: each new request is an appeal against them."""
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT reason FROM wear_exemptions WHERE user_id = ? AND id != ? AND status = 'declined' AND decided_by = 'judge' "
                                "AND decided_at > ? AND reason IS NOT NULL ORDER BY decided_at", (row["user_id"], row["id"], _iso(now - APPEAL_WINDOW)))
        return [r["reason"] for r in rows]

    def _health_renewal(self, row, now: datetime) -> bool:
        """A health exemption was in force within the last HEALTH_AUTO_HOURS: a new one is a renewal and goes to the judge."""
        since = _iso(now - timedelta(hours=HEALTH_AUTO_HOURS))
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND id != ? AND kind = 'exemption' AND status IN ('approved', 'ended') "
                                "AND (category = 'health' OR decided_by = 'judge_health') AND expires_at >= ?", (row["user_id"], row["id"], since)) is not None

    def _private_left(self, row, now: datetime) -> bool:
        """D140 (owner, 2026-12-07: "2 a week by code"): the code approves "people could see or feel it" PRIVATE_PER_WEEK times in any 7
        days; after that the judge decides (its prompt approves clothes or contact where others could see or feel it, so real cases pass)."""
        with self._core.transaction() as tx:
            used = tx.fetch_one("SELECT COUNT(*) AS n FROM wear_exemptions WHERE user_id = ? AND id != ? AND decided_by = 'private' "
                                "AND status IN ('approved', 'ended') AND decided_at >= ?",
                                (row["user_id"], row["id"], _iso(now - timedelta(days=7))))["n"]
        return used < PRIVATE_PER_WEEK

    def _rule(self, exemption_id: str, now: datetime) -> tuple[str, tuple[ActionSpec, ...]]:
        """Judges a 'requested' request that has a reason, and applies the ruling. Returns what to tell the wearer."""
        from exemptions.judge import Ruling

        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND status = 'requested'", (exemption_id,))
        if row is None:
            return "That request was already decided.", ()
        hygiene = row["kind"] == "hygiene"
        what = "an extra hygiene opening past this week's planned breaks" if hygiene else f"an exemption ({CATEGORIES.get(row['category'], 'something else')})"
        follow_up = row["follow_up"]
        first, _, answer = (row["reason"] or "").partition("\n---\n") if follow_up else (row["reason"] or "", "", "")
        declined = self._declined_lately(row, now)
        health = row["category"] == "health"
        from exemptions.judge import ExemptionRuling
        from infractions.judge import brings_nothing_new, is_health_or_safety
        health_like = health or is_health_or_safety(row["reason"])
        long_health = not hygiene and health_like and (_span(row) > timedelta(hours=HEALTH_AUTO_HOURS) or self._health_renewal(row, now))
        ruling = None
        school = self._school_day(row, now)
        if school:
            # Owner, 2026-12-05 (D110): his PE days. Approved by code, never a model (no wrong decline like 1 Dec), until the evening (D108).
            ruling = ExemptionRuling(Ruling.APPROVE, "It's a PE day, so school is approved.", by_code=True)
        private = not school and not hygiene and not health_like and is_seen_by_others(row["reason"]) and self._private_left(row, now)
        if private:
            # D133 (owner, 2026-12-06): "people could see or feel it" is approved by code, never a model, and before the appeal limits: it
            # always stays private. At most PRIVATE_AUTO_HOURS, like health.
            ruling = ExemptionRuling(Ruling.APPROVE, "It stays private: if someone could see or feel it there, it comes off.", by_code=True)
        if not school and not private and declined and not health and not is_health_or_safety(row["reason"]):
            if len(declined) > MAX_APPEALS:
                ruling = ExemptionRuling(Ruling.DECLINE, "You've already used your appeal today.", by_code=True)
            elif brings_nothing_new(answer if follow_up else first, declined):
                ruling = ExemptionRuling(Ruling.DECLINE, "Your appeal doesn't tell me anything new.", by_code=True)
        if ruling is None:
            ruling = self._judge.judge(what=what, length=_length(row), reason=answer if follow_up else first, earlier=first if follow_up else None,
                                       appeal_of="\n---\n".join(declined) or None, health=health, long_health=long_health)
        span = _span(row)
        if long_health and (ruling is None or ruling.ruling is not Ruling.APPROVE):
            # A health need never waits for a model or depends on its answer: the first HEALTH_AUTO_HOURS are approved by code; only the
            # rest is the judge's to refuse (owner, 2026-11-15).
            if not self._health_renewal(row, now):
                said = (ruling.reason + " " if ruling is not None and ruling.reason else "")
                ruling = ExemptionRuling(Ruling.APPROVE, f"{said}A health need comes first: {HEALTH_AUTO_HOURS} hours approved now. If you need "
                                         "longer, ask again and say what's going on.", by_code=True)
                span = timedelta(hours=HEALTH_AUTO_HOURS)
            elif ruling is None:
                ruling = ExemptionRuling(Ruling.APPROVE, f"A health need comes first: {HEALTH_AUTO_HOURS} more hours approved while I can't decide "
                                         "the rest.", by_code=True)
                span = timedelta(hours=HEALTH_AUTO_HOURS)
        elif health_like and ruling is not None and ruling.by_code:
            span = min(span, timedelta(hours=HEALTH_AUTO_HOURS))
        elif private:
            span = min(span, timedelta(hours=PRIVATE_AUTO_HOURS))
        if ruling is None:
            decision("exemptions", "Exemption request not judged yet (no usable answer from the model); retried on the next pass.", exemption_id=exemption_id)
            return f"I can't decide that right now. I'll tell you as soon as I have. {SAFETY_LINE}", ()
        if ruling.ruling is Ruling.UNCLEAR and follow_up is None:
            def ask(tx: Transaction, _s: object) -> None:
                tx.execute("UPDATE wear_exemptions SET status = 'draft', follow_up = ? WHERE id = ? AND status = 'requested'", (ruling.question, exemption_id))

            apply_transition(self._core, write=ask)
            decision("exemptions", "Exemption reason unclear: one follow-up question asked.", exemption_id=exemption_id, question=ruling.question)
            return ruling.question, ()
        approve = ruling.ruling is Ruling.APPROVE
        said = ruling.reason or ("Approved." if approve else "That isn't a reason to take it off.")
        if ruling.ruling is Ruling.UNCLEAR:
            said = "Still not specific enough to take it off."
        by = "school_day" if school else "private" if private else "judge_health" if ruling.by_code and approve else "judge"

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET status = ?, decided_at = ?, decided_by = ?, expires_at = ?, verdict_reason = ? WHERE id = ? AND status = 'requested'",
                              ("approved" if approve else "declined", _iso(now), by, _iso(self._ends_at(row, now, span)) if approve else None, said,
                               exemption_id)).rowcount == 1
            if done and self._owner and self._owner != row["user_id"]:       # a separate keyholder still hears about it
                enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_request", dedupe_key=f"exemption:ruled:{exemption_id}", now=now, immediate=True,
                                       text=f"{'Approved' if approve else 'Declined'}: {what}, {_length(row)}. {said}")
            return done

        if not apply_transition(self._core, write=write):
            return "That request was already decided.", ()
        decision("exemptions", f"Request {'approved' if approve else 'declined'} by the judge.", exemption_id=exemption_id, by=by, reason=said)
        if not approve:
            if len(declined) < MAX_APPEALS:
                appeal = self._open_appeal(row, now)
                if appeal is not None:
                    return (f"Declined. {said} You can appeal once: tell me what's new in your next message within "
                            f"{int(APPEAL_REPLY_WINDOW.total_seconds() // 60)} minutes, or press Add a reason. {SAFETY_LINE}",
                            (ActionSpec(action_id=f"exemption:reason:{appeal}", label="Add a reason"),))
                return f"Declined. {said} You can appeal once: ask again and tell me what's new. {SAFETY_LINE}", ()
            if self._record_override is None:
                return f"Declined. {said} That was your appeal for today. {SAFETY_LINE}", ()
            return (f"Declined. {said} That was your appeal. If you need it anyway, you can take it: the lock opens as usual, and it counts as an "
                    f"incident you disclosed yourself (it counts against you and gives a warning, nothing more). {SAFETY_LINE}",
                    (ActionSpec(action_id=f"exemption:anyway:{exemption_id}", label="Take it anyway", style="danger"),))
        self.tick(now)
        return f"{said} {self._approval_text(row, now)}", self._back_button(exemption_id)

    def _open_appeal(self, row, now: datetime) -> str | None:
        """D143: after a first decline, a draft copying its kind, category and length waits for his next message as the appeal. Only for
        exemptions (a hygiene request has its own buttons). None when another request is already open."""
        if row["kind"] != "exemption" or row["hours"] is None:
            return None

        def write(tx: Transaction, _s: object) -> str | None:
            if tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND status IN ('requested', 'approved')", (row["user_id"],)):
                return None
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (row["user_id"],))
            ident = str(uuid4())
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, category, hours, reason_asked_at, appeal_of) "
                       "VALUES (?, ?, 'draft', ?, ?, ?, ?, ?)", (ident, row["user_id"], _iso(now), row["category"], row["hours"], _iso(now), row["id"]))
            return ident

        return apply_transition(self._core, write=write)

    def arm_appeal(self, user_id: str, exemption_id: str, now: datetime) -> OutgoingMessage:
        """D143: "Add a reason" on a decline. His next message is the appeal, within APPEAL_REPLY_WINDOW of pressing."""
        def write(tx: Transaction, _s: object) -> bool:
            return tx.execute("UPDATE wear_exemptions SET reason_asked_at = ? WHERE id = ? AND user_id = ? AND status = 'draft' "
                              "AND appeal_of IS NOT NULL", (_iso(now), exemption_id, user_id)).rowcount == 1

        if not apply_transition(self._core, write=write):
            return OutgoingMessage(text=f"That appeal is no longer open. To ask again, start a new request. {SAFETY_LINE}")
        decision("exemptions", "Appeal armed by the button: his next message is the appeal.", exemption_id=exemption_id)
        return OutgoingMessage(text="Go ahead: what's new? Tell me in your next message.")

    def take_anyway(self, user_id: str, exemption_id: str, now: datetime) -> OutgoingMessage:
        """Owner, 2026-11-13: a request declined after its appeal, taken anyway. It opens as an approved one would, and in the same transaction it is
        recorded as an incident the wearer disclosed themselves (warning only)."""
        if self._record_override is None:
            return OutgoingMessage(text="That isn't available right now.")

        def write(tx: Transaction, _s: object) -> str:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND user_id = ? AND status = 'declined' AND decided_by = 'judge'", (exemption_id, user_id))
            if row is None:
                return "gone"
            if now - parse_iso(row["decided_at"]) > ANYWAY_VALID:
                return "late"
            if tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND status IN ('requested', 'approved')", (user_id,)):
                return "busy"
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (user_id,))
            tx.execute("UPDATE wear_exemptions SET status = 'approved', decided_at = ?, decided_by = 'wearer_override', expires_at = ? WHERE id = ? AND status = 'declined'",
                       (_iso(now), _iso(self._ends_at(row, now, _span(row))), exemption_id))
            if not self._record_override(tx, dict(row), now):
                raise RuntimeError("the override could not be recorded")
            return "ok"

        try:
            outcome = apply_transition(self._core, write=write)
        except Exception:
            logger.exception("Taking an exemption anyway failed; nothing was opened or recorded.")
            return OutgoingMessage(text="I couldn't do that just now, so nothing was opened or recorded. Try again in a moment.")
        if outcome == "gone":
            return OutgoingMessage(text="That request is no longer open to take.")
        if outcome == "late":
            return OutgoingMessage(text="That was too long ago. Ask again if you still need it.")
        if outcome == "busy":
            return OutgoingMessage(text="You already have a request open or running.")
        decision("exemptions", "Declined request taken anyway by the wearer: opening, recorded as a self-disclosed incident (warning only).", exemption_id=exemption_id)
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ?", (exemption_id,))
        self.tick(now)
        return OutgoingMessage(text=f"Taken anyway, and recorded as you disclosing it yourself. {self._approval_text(row, now)}", actions=self._back_button(exemption_id))

    def _rule_pending(self, now: datetime) -> None:
        """Requests the judge could not decide when they came in: retried each pass; after UNJUDGED_LIMIT closed, never as a decline."""
        if self._judge is None:
            return
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT id, user_id, requested_at FROM wear_exemptions WHERE status = 'requested' AND reason IS NOT NULL")
        for row in rows:
            if now - parse_iso(row["requested_at"]) > UNJUDGED_LIMIT:
                def close(tx: Transaction, _s: object, row=row) -> None:
                    if tx.execute("UPDATE wear_exemptions SET status = 'declined', decided_at = ?, decided_by = 'unjudged' WHERE id = ? AND status = 'requested'",
                                  (_iso(now), row["id"])).rowcount == 1:
                        enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:unjudged:{row['id']}", now=now,
                                               immediate=True, text=f"I couldn't decide your request in time, so nothing changed. Ask again if you still need it. {SAFETY_LINE}")

                apply_transition(self._core, write=close)
                decision("exemptions", "Exemption request closed undecided: the judge gave no usable answer in time (not a decline).", exemption_id=row["id"])
                continue
            text, actions = self._rule(row["id"], now)
            with self._core.transaction() as tx:
                still = tx.fetch_one("SELECT status FROM wear_exemptions WHERE id = ?", (row["id"],))["status"]
            if still == "requested":
                continue                    # still not judged: nothing to tell yet

            def tell(tx: Transaction, _s: object, row=row, text=text, actions=actions) -> None:
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:ruling:{row['id']}", now=now, immediate=True,
                                       text=text, actions=actions)

            apply_transition(self._core, write=tell)

    def end_early(self, user_id: str, exemption_id: str, now: datetime) -> OutgoingMessage:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND user_id = ? AND status = 'approved'", (exemption_id, user_id))
        if row is None:
            return OutgoingMessage(text="That exemption is already over.")
        if row["opened_at"] is None:
            self._end(row, now, "wearer_returned")
            return OutgoingMessage(text="Welcome back. Your exemption has ended.")
        status = self._opening.status(opened_at=parse_iso(row["opened_at"])) if self._opening is not None else None
        if status is None:
            return OutgoingMessage(text="I can't check Chaster right now, so I can't confirm you're back yet. Please try again in a moment.", actions=self._back_button(exemption_id))
        if status.is_open:
            return OutgoingMessage(text="Chaster still shows your lock as open. Relock it there, then press this again.", actions=self._back_button(exemption_id))
        return OutgoingMessage(text=self._settle(row, status.relocked_at, now))

    # ------------------------------------------------------------------ the keyholder

    def decide(self, *, actor: str, exemption_id: str, approve: bool, now: datetime) -> ExemptionDecision:
        """Reads only the request: no Penalty Window, no Trust, no history (I7). The Penalty Window is touched afterwards by `tick()`, and only on an approval."""
        if self._owner is None or not isinstance(actor, str) or not hmac.compare_digest(actor.encode("utf-8"), self._owner.encode("utf-8")):
            return ExemptionDecision.NOT_OWNER
        decision = ExemptionDecision.APPROVED if approve else ExemptionDecision.DECLINED

        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND status = 'requested'", (exemption_id,))
            if row is None:
                return False
            if row["user_id"] == actor:         # live, 2026-11-13: the wearer got the keyholder's button and approved their own request
                return None
            expires = self._ends_at(row, now, _span(row))
            tx.execute("UPDATE wear_exemptions SET status = ?, decided_at = ?, decided_by = ?, expires_at = ? WHERE id = ?",
                       (decision.value, _iso(now), actor, _iso(expires) if approve else None, exemption_id))
            if approve:
                enqueue_in_transaction(
                    tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:decision:{exemption_id}", now=now, immediate=True,
                    text=self._approval_text(row, now, tx),
                    actions=self._back_button(exemption_id))
            else:
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:decision:{exemption_id}", now=now, immediate=True,
                                       text=f"Your {'hygiene opening' if row['kind'] == 'hygiene' else 'exemption'} wasn't approved this time. {SAFETY_LINE}")
            return True

        done = apply_transition(self._core, write=write)
        if done is None:
            _log("exemptions", "A request's own wearer pressed the keyholder's button: refused.", exemption_id=exemption_id)
            return ExemptionDecision.NOT_OWNER
        if not done:
            return ExemptionDecision.NOT_PENDING
        _log("exemptions", f"Request {decision.value} by the keyholder.", exemption_id=exemption_id)
        if approve:
            self.tick(now)
        return decision

    # ------------------------------------------------------------------ the periodic pass

    def tick(self, now: datetime) -> None:
        """Brings the Penalty Window in line with the exemptions in force. Idempotent and never raises: a failure is retried on the next pass."""
        try:
            self._rule_pending(now)
        except Exception:
            logger.exception("Pending exemption requests could not be judged; retrying on the next pass.")
        try:
            self._check_relock_pictures(now)
        except Exception:
            logger.exception("Relock pictures could not be checked; retrying on the next pass.")
        with self._core.transaction() as tx:
            rows = tx.fetch_all("SELECT * FROM wear_exemptions WHERE status = 'approved'")
        for row in rows:
            try:
                expired = parse_iso(row["expires_at"]) <= now
                if self._opening is not None and self._is_unclear(row, now) and self._read_unclear(row, now):
                    continue                        # the next pass sees the opened row
                if self._opening is not None and row["opened_at"] is None and not expired:
                    self._open(row, now)
                if expired and row["opened_at"] is not None:
                    self._after_time(row, now)
                elif expired:
                    self._end(row, now, "expired")
                    if row["opening_saved_json"] and self._opening is not None and not self._opening.restore(json.loads(row["opening_saved_json"])):
                        self._queue_restore(row, now)       # it never opened, but the opening's length had been set for it
                else:
                    if row["opened_at"] is not None:
                        self._warn_before_end(row, now)
                    self._apply(row, now)
            except Exception:
                logger.exception("An exemption could not be applied; retrying on the next pass.")

    def _warn_before_end(self, row, now: datetime) -> None:
        """D214 (owner, 2026-12-15: "Add it, but for hygiene I think 10 minutes before is better"): one reminder before an open lock is due back,
        HYGIENE_WARN_BEFORE before a hygiene opening ends, WARN_BEFORE before an exemption or a release. Its key carries the end, so an extension
        warns again before the new end. A lock already relocked is not warned."""
        if row["relocked_at"] is not None:
            return
        end = parse_iso(row["expires_at"])
        hygiene = row["kind"] in ("hygiene", "hygiene_health") and row["decided_by"] != RELEASE
        lead = HYGIENE_WARN_BEFORE if hygiene else WARN_BEFORE
        if not end - lead <= now < end:
            return
        key = f"exemption:soon:{row['id']}:{row['expires_at']}"
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                return                              # warned already: Chaster is not asked again
        # Live, 2026-12-21: relocked in Chaster without pressing I'm back, he got "9 minutes left... relock" half a minute later. Chaster is
        # asked first; relocked there settles it now. Unreadable: the reminder goes as before (better one too many than a missed relock).
        status = self._opening.status(opened_at=parse_iso(row["opened_at"])) if self._opening is not None else None
        if status is not None and not status.is_open:
            self._settle(row, status.relocked_at, now)
            return
        minutes = max(1, round((end - now).total_seconds() / 60))
        until = self._clock(end, now)
        what = ("hygiene opening" if hygiene else "release" if row["decided_by"] == RELEASE else "exemption")
        more = " If you need longer, tell me why." if row["kind"] == "exemption" and row["decided_by"] != RELEASE else ""
        text = f"{minutes} minutes left on your {what}: relock in Chaster by {until}, then press I'm back.{more}"
        apply_transition(self._core, write=lambda tx, _s: enqueue_in_transaction(
            tx, user_id=row["user_id"], kind="exemption_opening", dedupe_key=key, now=now, immediate=True,
            text=text, actions=self._back_button(row["id"])))

    def _check_relock_pictures(self, now: datetime) -> None:
        """Owner, 2026-11-15: RELOCK_PICTURE_WITHIN after a planned hygiene relock, Chaster's verification pictures are read. A picture from just
        before the relock to RELOCK_PICTURE_WITHIN after it counts; none at all = the wearer is asked to explain. G2 (owner, 2026-11-15): a
        health opening is checked too (it restricts nothing; a health explanation is excused by code); an unreadable Chaster is retried and, after RELOCK_PICTURE_GIVE_UP, dropped (unknown never counts against him)."""
        if self.relock_pictures is None:
            return
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM wear_exemptions WHERE kind IN ('hygiene', 'hygiene_health') AND relocked_at IS NOT NULL "
                                                  "AND picture_checked_at IS NULL AND relocked_at <= ?", (_iso(now - RELOCK_PICTURE_WITHIN),))]
        for row in rows:
            relocked = parse_iso(row["relocked_at"])
            if self.picture_required is not None and not self.picture_required(relocked):
                self._picture_outcome(row, "not_required", now)
                continue
            found = self.relock_pictures(relocked - timedelta(minutes=5), relocked + RELOCK_PICTURE_WITHIN)
            if found is None:
                if now - relocked > RELOCK_PICTURE_GIVE_UP:
                    self._picture_outcome(row, "unknown", now)
                continue
            if self._picture_outcome(row, "sent" if found else "missing", now) and not found and self.raise_missing_picture is not None:
                self.raise_missing_picture(row, now)
                decision("exemptions", "No relock picture after a hygiene opening; the wearer is asked to explain.", exemption_id=row["id"])

    def _picture_outcome(self, row: dict, outcome: str, now: datetime) -> bool:
        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET picture_checked_at = ?, picture_outcome = ? WHERE id = ? AND picture_checked_at IS NULL",
                              (_iso(now), outcome, row["id"])).rowcount
            if done:
                write_event(tx, DomainEvent(event_type="exemptions.relock_picture_checked", source_module="exemptions", occurred_at=now,
                                            payload={"exemption_id": row["id"], "outcome": outcome}))
            return bool(done)

        return apply_transition(self._core, write=write)

    def wear_exemption_in_force(self, user_id: str) -> bool:
        """A real wear exemption (not a hygiene opening) is in force. Owner, 2026-11-14: no obedience tasks during one; a hygiene opening
        must not cancel a task, or asking for one would be a way out of it."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE user_id = ? AND status = 'approved' AND kind = 'exemption'",
                                (user_id,)) is not None

    def in_force(self, user_id: str) -> str | None:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT id FROM wear_exemptions WHERE user_id = ? AND status = 'approved'", (user_id,))
        return None if row is None else row["id"]

    def in_force_kind(self, user_id: str) -> str | None:
        """D196: the kind of the approved exemption in force ('exemption', 'hygiene', 'hygiene_health', D242 'release'), or None. Until it is relocked, so an
        overdue one is still in force."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT kind, decided_by FROM wear_exemptions WHERE user_id = ? AND status = 'approved'", (user_id,))
        return None if row is None else _opening_kind(row)

    # ------------------------------------------------------------------ internals

    def _planned_this_week(self, user_id: str, now: datetime) -> int:
        """Openings the bot really made for planned breaks. A health need never appears here."""
        with self._core.transaction() as tx:
            # A double opening (owner, 2026-11-29) counts as two breaks.
            return tx.fetch_one("SELECT COALESCE(SUM(CASE WHEN decided_by = 'allowance_double' THEN 2 ELSE 1 END), 0) AS n FROM wear_exemptions "
                                "WHERE user_id = ? AND kind = 'hygiene' AND opened_at IS NOT NULL AND opened_at > ?",
                                (user_id, _iso(now - ALLOWANCE_WINDOW)))["n"]

    def _ask_keyholder(self, row, now: datetime) -> OutgoingMessage:
        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE wear_exemptions SET status = 'requested', requested_at = ? WHERE id = ? AND status = 'draft'", (_iso(now), row["id"]))
            if self._owner:
                enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_request", dedupe_key=f"exemption:request:{row['id']}", now=now, immediate=True,
                                       text=f"Hygiene opening request: {row['minutes']} minutes, past this week's planned breaks. A health need never comes here.",
                                       actions=(ActionSpec(action_id=f"exemption:approve:{row['id']}", label="Approve", style="success"),
                                                ActionSpec(action_id=f"exemption:decline:{row['id']}", label="Decline", style="secondary")))

        apply_transition(self._core, write=write)
        decision("exemptions", "Hygiene opening past the allowance sent to the keyholder.", exemption_id=row["id"], minutes=row["minutes"])
        return OutgoingMessage(text=f"Sent to your keyholder. I'll tell you as soon as they answer. {SAFETY_LINE}")

    def _school_day(self, row, now: datetime) -> bool:
        """D110: a school or work exemption of a day or less, asked on one of `school_days` (local), with the same-evening end in force."""
        if not self.school_days or self.local_zone is None or row["kind"] != "exemption" or row["category"] != "work_school":
            return False
        day = now.astimezone(self.local_zone).date()
        return bool(row["hours"]) and row["hours"] <= 24 and day.weekday() in self.school_days and day not in self.days_off

    def _ends_at(self, row, now: datetime, span: timedelta) -> datetime:
        """When an approved request ends: `now + span`, except a school or work exemption of a day or less (D108), which ends at
        WORK_SCHOOL_RELOCK_BY that local day, or WORK_SCHOOL_MIN after `now` when that is later; never later than `now + span`."""
        end = now + span
        if (self.local_zone is None or row["kind"] != "exemption" or row["category"] != "work_school" or span > timedelta(hours=24)):
            return end
        local = now.astimezone(self.local_zone)
        evening = datetime.combine(local.date(), WORK_SCHOOL_RELOCK_BY, tzinfo=self.local_zone).astimezone(timezone.utc)
        return min(end, max(evening, now + WORK_SCHOOL_MIN))

    def _approval_text(self, row, now: datetime, tx: Transaction | None = None) -> str:
        length = _length(row)
        if row["kind"] == "exemption" and row["hours"] and self.local_zone is not None:
            end = self._ends_at(row, now, _span(row))
            if end < now + _span(row):
                until = (f"Your exemption is approved until {end.astimezone(self.local_zone).strftime('%H:%M')}: a school or work exemption "
                         "ends when you're home.")
                if self._opening is None:
                    return f"{until} A Penalty Window, if there is one, is paused for that time. Tell me when you're back, or it simply ends then."
                return (f"{until} I'm opening your lock now: the combination appears in Chaster, not here. A Penalty Window, if there is one, "
                        "is paused for that time. Relock in Chaster by then and press the button below.")
        if row["kind"] != "exemption":
            from reminders.service import due_in_transaction, mark_in_transaction, take
            if tx is not None:
                show = due_in_transaction(tx, row["user_id"], "skin_check", now)
                if show:
                    mark_in_transaction(tx, row["user_id"], "skin_check", now)
            else:
                show = take(self._core, row["user_id"], "skin_check", now)
            skin = (" Check your skin: redness, numbness or broken skin means you stay unlocked to heal, no consequence. Tell me if so."
                    if show else "")    # owner, 2026-11-16 (6f, A0b): once a week
            return (f"Approved: a {length} hygiene opening. I'm opening your lock now, and the combination appears in Chaster. When you're done, "
                    f"relock there and press the button below.{self.relock_words()}{skin}")
        if self._opening is None:
            return (f"Your exemption is approved for {length}. A Penalty Window, if there is one, is paused for that time and continues where it left off. Any penalty freeze on your lock is "
                    "lifted as soon as the system is allowed to act. Tell me when you're back, or it simply ends on time.")
        return (f"Your exemption is approved for {length}. I'm opening your lock now: the combination appears in Chaster, not here. A Penalty Window, if there is one, is paused for that time. "
                "When you're back, relock in Chaster and press the button below.")

    @staticmethod
    def _back_button(exemption_id: str) -> tuple[ActionSpec, ...]:
        return (ActionSpec(action_id=f"exemption:end:{exemption_id}", label="I'm back", style="primary"),)

    def _open(self, row, now: datetime) -> None:
        """Claimed before the call. Tried once, except that a halt or a provable refusal leaves it claimable, so the opening goes out when the halt clears."""
        if row["opening_claimed_at"] is not None:
            return

        lock_id = self._opening.lock_id                 # before the transaction: finding the lock may read this database itself (D159)

        def claim(tx: Transaction, _s: object) -> bool:
            return tx.execute("UPDATE wear_exemptions SET opening_claimed_at = ?, opening_lock_id = ? WHERE id = ? AND status = 'approved' AND opening_claimed_at IS NULL",
                              (_iso(now), lock_id, row["id"])).rowcount == 1

        if not apply_transition(self._core, write=claim):
            return
        hours = row["hours"] if row["hours"] else row["minutes"] / 60
        if row["kind"] == "exemption" and row["category"] == "work_school" and row["expires_at"]:
            # D108: Chaster's opening shows the same-evening end, not the 24 hours asked for (never longer than asked).
            hours = max(min(hours, (parse_iso(row["expires_at"]) - now).total_seconds() / 3600), 0.25)
        result = self._opening.open_for(hours)
        opened = result.outcome.value == "opened"
        release = row["decided_by"] == RELEASE
        # A halt, or a lock that could not even be read: nothing was sent, so it is tried again on every pass (D159: before, one unreachable moment
        # ended an approved opening). A release gives its token back instead and comes again by itself.
        retry = not release and (result.outcome.value == "halted" or (result.outcome.value == "unavailable" and result.detail == "read_failed"))
        waited = row["opening_outcome"] in NOT_SENT
        outcome = f"{UNCLEAR}{result.detail}" if result.outcome.value == "ambiguous" else result.detail or result.outcome.value
        never = release and result.outcome.value in ("halted", "unavailable")
        decision("exemptions", f"Chaster opening: {result.outcome.value}.", exemption_id=row["id"], kind=row["kind"], detail=result.detail,
                 lock_id=lock_id, saved_settings=result.saved)

        def record(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE wear_exemptions SET opened_at = ?, opening_saved_json = ?, opening_outcome = ?, opening_claimed_at = CASE WHEN ? THEN NULL ELSE opening_claimed_at END WHERE id = ?",
                       (_iso(now) if opened else None, json.dumps(result.saved) if result.saved else None, outcome, 1 if retry else 0, row["id"]))
            if never:
                tx.execute("UPDATE wear_exemptions SET status = 'ended', ended_at = ?, end_reason = 'not_opened' WHERE id = ?", (_iso(now), row["id"]))
            if release:
                self._release_told(tx, row, result.outcome.value, now)
                return
            what = "hygiene opening" if row["kind"] != "exemption" else "exemption"
            if retry and result.outcome.value == "halted":
                text = f"Your {what} is approved, but I'm not allowed to act on Chaster right now, so your lock isn't open yet. I'll open it as soon as I can. {SAFETY_LINE}"
            elif retry:
                text = f"Your {what} is approved, but I can't reach your lock in Chaster right now. I keep trying and tell you when it's open. {SAFETY_LINE}"
            elif opened and waited:
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_opening", dedupe_key=f"exemption:open_now:{row['id']}", now=now, immediate=True,
                                       text="Your lock is open now: the combination appears in Chaster. When you're back, relock there and press the button.",
                                       actions=self._back_button(row["id"]))
                return
            elif not opened:
                text = f"Your {what} is approved, but I couldn't open your lock. Your keyholder has been told. {SAFETY_LINE}"
                if self._owner:
                    enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_opening", dedupe_key=f"exemption:failed:{row['id']}", now=now, immediate=True,
                                           text=f"An approved exemption could not open the lock ({result.detail or result.outcome.value}). Please open it by hand if it's needed.")
            else:
                return
            enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_opening", dedupe_key=f"exemption:opening:{row['id']}", now=now, immediate=True, text=text)

        apply_transition(self._core, write=record)
        if not opened and not retry:
            approved = "release" if release else "hygiene opening" if row["kind"] != "exemption" else "exemption"
            self._tell(f"not_opened:release:{now.date().isoformat()}" if release else f"not_opened:{row['id']}", f"I couldn't open their lock for an approved {approved} ({result.detail or result.outcome.value}). "
                                                  "If they need to get out, open it by hand in Chaster: the hygiene opening on their lock.")

    def _tell(self, key: str, text: str) -> None:
        """D159: to the person who holds the keyholder account, for a wearer whose database knows no owner. Never raises."""
        if self._owner is not None or self.tell_owner is None:
            return
        try:
            self.tell_owner(key, text)
        except Exception:
            logger.exception("The keyholder could not be told about an opening.")

    # ------------------------------------------------------------------ a release through the hygiene opening (D159, owner 2026-12-10)

    def open_release(self, user_id: str, release_id: str, now: datetime, *, hours: int = RELEASE_HOURS) -> str:
        """An authorised release of a wearer whose lock stays locked: opened like an exemption, with the same relock check. Returns what came of
        it: "opened", "halted" (nothing was sent), "unavailable" (provably nothing opened) or "ambiguous". Once per release id; never while
        another exemption runs. The caller (the executor) already claimed the release and applied its own gates."""
        if self._opening is None:
            return "unavailable"

        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM wear_exemptions WHERE id = ? OR (user_id = ? AND status = 'approved')", (release_id, user_id)) is not None:
                return False
            tx.execute("DELETE FROM wear_exemptions WHERE user_id = ? AND status = 'draft'", (user_id,))
            tx.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, requested_at, decided_at, decided_by, expires_at, hours, category, kind) "
                       "VALUES (?, ?, 'approved', ?, ?, ?, ?, ?, ?, 'other', 'exemption')",
                       (release_id, user_id, _iso(now), _iso(now), _iso(now), RELEASE, _iso(now + timedelta(hours=hours)), hours))
            write_event(tx, DomainEvent(event_type="exemptions.release_opening_started", source_module="exemptions", occurred_at=now,
                                        payload={"exemption_id": release_id, "hours": hours}))
            return True

        if not apply_transition(self._core, write=write):
            return {True: "opened", False: "unavailable", None: "unavailable"}[self.release_outcome(release_id)]
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ?", (release_id,))
        self._open(row, now)
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT opened_at, opening_outcome, status FROM wear_exemptions WHERE id = ?", (release_id,))
        if row["opened_at"] is not None:
            return "opened"
        if row["status"] == "ended":
            return "halted" if row["opening_outcome"] == "halted" else "unavailable"
        return "ambiguous"

    def release_outcome(self, release_id: str) -> bool | None:
        """True = the lock was opened for this release; False = it never was; None = not known (yet)."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT opened_at, status FROM wear_exemptions WHERE id = ?", (release_id,))
        if row is None:
            return None
        return True if row["opened_at"] is not None else False if row["status"] == "ended" else None

    def _release_told(self, tx: Transaction, row, outcome: str, now: datetime) -> None:
        if outcome == "opened":
            until = parse_iso(row["expires_at"]).astimezone(self.local_zone).strftime("%H:%M") if self.local_zone is not None else None
            by = f" by {until}" if until else ""
            # D244 (live, 2026-12-19: another wearer asked three times whether he could come, and read "under the hygiene opening" as a hygiene
            # break): a release says plainly that coming is allowed and that Chaster's label is only how the lock opens.
            text = (f"You're released for {_hours(row['hours'])}, and you may come if you want: during a release it never counts against you. "
                    "Your lock is open now: the combination appears in Chaster, which calls it a hygiene opening; it is your release, not one of "
                    "your hygiene breaks. "
                    f"It doesn't end your lock: that simply goes on once you relock. Relock in Chaster{by} and press the button when you're back. "
                    f"If you'd rather stay in, just relock right away.{self.release_words()}")
            enqueue_in_transaction(tx, user_id=row["user_id"], kind="release_opening", dedupe_key=f"release:opening:{row['id']}", now=now, immediate=True,
                                   text=text, actions=self._back_button(row["id"]))
            return
        sure = outcome in ("halted", "unavailable")
        text = ("I couldn't open your lock for your release just now. " +
                ("Your token is back, and I'll try again. " if sure else "Chaster's answer was unclear; I'm checking. ") +
                (f"Your keyholder has been told. {SAFETY_LINE}" if outcome != "halted" else SAFETY_LINE))
        enqueue_in_transaction(tx, user_id=row["user_id"], kind="release_opening", dedupe_key=f"release:not_opened:{row['user_id']}:{now.date().isoformat()}",
                               now=now, immediate=True, text=text)

    def read_overdue_opening(self, user_id: str, now: datetime):
        """D291: what Chaster shows now for an opening whose time is over but that is not settled here yet (the bot was off when he relocked), or
        None when there is none or it can't be read. Read-only: the next pass settles it."""
        if self._opening is None:
            return None
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT opened_at FROM wear_exemptions WHERE user_id = ? AND status = 'approved' AND opened_at IS NOT NULL "
                               "AND expires_at <= ? ORDER BY opened_at DESC LIMIT 1", (user_id, _iso(now)))
        return self._opening.status(opened_at=parse_iso(row["opened_at"])) if row is not None else None

    @staticmethod
    def _is_unclear(row, now: datetime) -> bool:
        if row["opened_at"] is not None or row["opening_claimed_at"] is None:
            return False
        outcome = row["opening_outcome"]
        return outcome.startswith(UNCLEAR) if outcome else now - parse_iso(row["opening_claimed_at"]) >= LOST_AFTER

    def _read_unclear(self, row, now: datetime) -> bool:
        """D159: an opening whose answer was unclear is looked up in Chaster until its time is over: open, or relocked since, means it did open.
        True when that was found (the relock is then checked like any other)."""
        claimed = parse_iso(row["opening_claimed_at"])
        status = self._opening.status(opened_at=claimed)
        if status is None or not (status.is_open or status.relocked_at is not None):
            return False

        def write(tx: Transaction, _s: object) -> bool:
            if tx.execute("UPDATE wear_exemptions SET opened_at = ?, opening_outcome = 'read_open' WHERE id = ? AND opened_at IS NULL AND status = 'approved'",
                          (_iso(claimed), row["id"])).rowcount != 1:
                return False
            if row["decided_by"] == RELEASE:
                self._release_told(tx, row, "opened", now)
            elif status.is_open:
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_opening", dedupe_key=f"exemption:read_open:{row['id']}", now=now, immediate=True,
                                       text="Chaster shows your lock did open after all: the combination is there. Relock in Chaster when you're back and press the button.",
                                       actions=self._back_button(row["id"]))
            return True

        done = bool(apply_transition(self._core, write=write))
        if done:
            decision("exemptions", "An opening with an unclear answer did open: Chaster shows it.", exemption_id=row["id"], kind=row["kind"])
        return done

    def _after_time(self, row, now: datetime) -> None:
        """The approved time is over: relocked means settled, still open means one reminder, and an unreadable Chaster means trying again next pass."""
        status = self._opening.status(opened_at=parse_iso(row["opened_at"])) if self._opening is not None else None
        if status is None:
            return
        if not status.is_open:
            self._settle(row, status.relocked_at, now)
            return
        if row["kind"] == "hygiene_health":
            self._review_claim_still_open(row, now)
            return                                  # a health need is not chased

        def remind(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE wear_exemptions SET overdue_notified_at = ? WHERE id = ? AND overdue_notified_at IS NULL", (_iso(now), row["id"])).rowcount == 1:
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_overdue", dedupe_key=f"exemption:overdue:{row['id']}", now=now, immediate=True,
                                       text=f"Your {'release' if row['decided_by'] == RELEASE else 'exemption'} time is over and Chaster still shows your lock as open. Please relock it there. {SAFETY_LINE}", actions=self._back_button(row["id"]))

        apply_transition(self._core, write=remind)

    def _settle(self, row, relocked_at: datetime | None, now: datetime) -> str:
        """Closed on Chaster. On time ends quietly. Late goes to the signals path. A close with no log entry is not guessed at: the keyholder is told."""
        expires = parse_iso(row["expires_at"])
        late = relocked_at is not None and relocked_at > expires and row["kind"] != "hygiene_health"
        if late and row["decided_by"] == RELEASE and self.release_relock is not None and not self.release_relock():
            late = False                            # their "release relock" switch is off: relocking later has no consequence
        reason = "relocked_late" if late else "relocked_on_time" if relocked_at is not None else "closed_unverified"

        def record(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE wear_exemptions SET relocked_at = ? WHERE id = ?", (_iso(relocked_at) if relocked_at else None, row["id"]))
            filed = late and self._raise_overrun is not None and self._raise_overrun(tx, dict(row), relocked_at, now)
            if relocked_at is not None and self.raise_claim is not None and _health_like(row):
                self._review_claim(tx, row, relocked_at, now)
            if reason == "relocked_on_time" and _earns_on_time(row) and self.hygiene_trust_domain:
                write_event(tx, DomainEvent(event_type="hygiene_opening.relocked_on_time", source_module="exemptions",
                                            payload={"exemption_id": row["id"], "trust_domain": self.hygiene_trust_domain, "kind": row["kind"],
                                                     "double": row["decided_by"] == "allowance_double"},
                                            occurred_at=now))
            if self._owner and ((late and not filed) or relocked_at is None):
                text = (f"An exemption's lock was relocked after the approved time ({_length(row)})." if late else
                        "An exemption's lock shows closed on Chaster, but its log has no relock entry, so I can't say when.")
                enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_opening", dedupe_key=f"exemption:settled:{row['id']}", now=now, immediate=True, text=text)

        apply_transition(self._core, write=record)
        if relocked_at is None:
            self._tell(f"settled:{row['id']}", "Their lock shows closed on Chaster after an opening, but its log has no relock entry, so I can't say when.")
        self._end(row, now, reason)
        restored = None
        if self._opening is not None and row["opening_saved_json"]:
            restored = self._opening.restore(json.loads(row["opening_saved_json"]))
            if not restored:
                logger.warning("The lock's own opening settings could not be put back yet.")
                self._queue_restore(row, now)
        decision("exemptions", f"Lock closed again on Chaster: {reason}.", exemption_id=row["id"], kind=row["kind"], approved_until=row["expires_at"],
                 relocked_at=_iso(relocked_at) if relocked_at else None, settings_restored=restored, sent_to_overrun_check=late or None)
        if late:
            return "Welcome back. You relocked after the approved time, so I'll ask you what happened. If it was a health or safety need, you can say so."
        if row["kind"] != "exemption":
            return "Thanks, Chaster shows you're relocked."
        if row["decided_by"] == RELEASE:
            return "Welcome back. Chaster shows you're relocked, and your lock simply goes on." if relocked_at else "Welcome back."
        return "Welcome back. Chaster confirms you relocked in time, and your exemption has ended." if relocked_at else "Welcome back. Your exemption has ended."

    def _review_claim(self, tx: Transaction, row, ended_at: datetime | None, now: datetime) -> bool:
        """G5: afterwards only, in the caller's transaction. A failure here never touches the opening itself."""
        try:
            asked = parse_iso(row["requested_at"] or row["created_at"])
            declined = _declined_in(tx, row["user_id"], _iso(asked - DECLINED_LOOKBACK), _iso(asked))
            return bool(self.raise_claim(tx, dict(row), ended_at, declined, now))
        except Exception:
            logger.exception("A health claim could not be put up for review.")
            return False

    def _review_claim_still_open(self, row, now: datetime) -> None:
        from infractions.health_claims import STILL_OPEN
        if self.raise_claim is None or row["opened_at"] is None or now - parse_iso(row["opened_at"]) < STILL_OPEN:
            return
        apply_transition(self._core, write=lambda tx, _s: self._review_claim(tx, row, None, now))

    def _queue_restore(self, row, now: datetime) -> None:
        if self._owner:
            def write(tx: Transaction, _s: object) -> None:
                enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_opening", dedupe_key=f"exemption:restore:{row['id']}", now=now,
                                       text=f"I couldn't put the hygiene opening's own settings back after an exemption. They should be: {row['opening_saved_json']}.")

            apply_transition(self._core, write=write)
        else:
            self._tell(f"restore:{row['id']}", f"I couldn't put the hygiene opening's own settings back on their lock. They should be: {row['opening_saved_json']}.")

    def _apply(self, row, now: datetime) -> None:
        if row["kind"] != "exemption":
            return                                  # a hygiene break does not pause a Penalty Window
        window = self._penalties.get_active_or_frozen_penalty_window()
        if window is None:
            return
        partner = row["decided_by"] == "partner"
        with self._core.transaction() as tx:
            done = tx.fetch_one("SELECT 1 FROM freeze_periods WHERE penalty_window_id = ? AND "
                                + ("authorization_decision_id = ?" if partner else "exemption_id = ?"), (window.id, row["id"]))
        if done is None:
            # A partner release pauses as partnered intimacy (philosophy 4.4): its id is the authorization, never an exemption (schema CHECK).
            ids = {"authorization_decision_id": row["id"]} if partner else {"exemption_id": row["id"]}
            self._penalties.freeze(window.id, _freeze_reason(row), now=now, expires_at=parse_iso(row["expires_at"]), **ids)

    def _end(self, row, now: datetime, reason: str) -> None:
        with self._core.transaction() as tx:
            open_freeze = tx.fetch_one("SELECT penalty_window_id FROM freeze_periods WHERE (exemption_id = ? OR authorization_decision_id = ?) "
                                       "AND ended_at IS NULL", (row["id"], row["id"]))
        if open_freeze is not None:
            self._penalties.resume(open_freeze["penalty_window_id"], _freeze_reason(row), now=now)

        def write(tx: Transaction, _s: object) -> None:
            cursor = tx.execute("UPDATE wear_exemptions SET status = 'ended', ended_at = ?, end_reason = ? WHERE id = ? AND status = 'approved'", (_iso(now), reason, row["id"]))
            if cursor.rowcount == 1:
                decision("exemptions", f"Exemption ended: {reason}.", exemption_id=row["id"], kind=row["kind"])
                # Review 2026-11-30: a partner release paid for but never opened (halt, Chaster refused) gives its token back, once.
                state = tx.fetch_one("SELECT w.decided_by, w.opened_at, p.spend_entry_id FROM wear_exemptions w LEFT JOIN partner_releases p "
                                     "ON p.exemption_id = w.id WHERE w.id = ?", (row["id"],))
                refund = getattr(self, "partner_refund", None)
                if (state is not None and state["decided_by"] == "partner" and state["opened_at"] is None and state["spend_entry_id"]
                        and refund is not None and refund(tx, state["spend_entry_id"], now)):
                    decision("exemptions", "A partner release never opened: its token was given back.", exemption_id=row["id"])
                    enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_ended", dedupe_key=f"exemption:partner_refund:{row['id']}",
                                           now=now, immediate=True, text="The lock never opened for your partner release, so its token is back.")
            if cursor.rowcount == 1 and reason == "expired" and not (row["decided_by"] == RELEASE and row["opened_at"] is None):
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_ended", dedupe_key=f"exemption:ended:{row['id']}", now=now, immediate=True,
                                       text="Your exemption has ended. Welcome back.")

        apply_transition(self._core, write=write)

    def _running_card(self, exemption_id: str) -> OutgoingMessage:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT decided_by FROM wear_exemptions WHERE id = ?", (exemption_id,))
        if row is not None and row["decided_by"] == RELEASE:
            return OutgoingMessage(text="You're out on your release right now. Relock in Chaster and press the button when you're back.",
                                   actions=self._back_button(exemption_id))
        return OutgoingMessage(text="You already have an exemption running. Tell me when you're back, or it simply ends on time. If you need longer, "
                                    "just tell me how much and why.",
                               actions=(ActionSpec(action_id=f"exemption:end:{exemption_id}", label="I'm back", style="primary"),))

    # ------------------------------------------------------------------ D212: more time on a running exemption, asked for in plain words

    def ask_longer(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """D212 (owner, 2026-12-15: "Don't do a button, just when I ask, it understands"): asking for more time while an exemption runs. With a
        reason in the same message the judge rules at once; otherwise the next message is the reason. None when no exemption of theirs runs."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE user_id = ? AND status = 'approved' AND kind = 'exemption' AND decided_by != ? "
                               "ORDER BY decided_at DESC LIMIT 1", (user_id, RELEASE))
        if row is None:                                          # D217: past its end but not relocked yet it is still his to extend
            return None
        extra = extra_hours(text)
        apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "UPDATE wear_exemptions SET extend_hours = ?, extend_asked_at = ?, extend_reason = NULL, extend_follow_up = NULL WHERE id = ? AND status = 'approved'",
            (extra, _iso(now), row["id"])))
        decision("exemptions", "More time asked for on a running exemption.", exemption_id=row["id"], hours=extra)
        if _reason_besides(text) and self._judge is not None:
            with self._core.transaction() as tx:
                row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ?", (row["id"],))
            return self._rule_extension(row, text, now)
        if self._judge is None:
            return OutgoingMessage(text=f"More time isn't something I can decide on my own here: ask your keyholder. {SAFETY_LINE}")
        ask = f"{_hours(extra)} more: what's still going on?" if extra else "How much longer do you need, and what's still going on?"
        return OutgoingMessage(text=f"{ask} A sentence or two; I decide on that.")

    def _extension_waiting(self, tx: Transaction, user_id: str, now: datetime):
        row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE user_id = ? AND status = 'approved' AND extend_asked_at IS NOT NULL "
                           "ORDER BY extend_asked_at DESC LIMIT 1", (user_id,))
        # D216 (live, 2026-12-17): asked 8 s before the end, the judge's question came after it, and the answer was dropped because the
        # exemption had ended meanwhile. A request made while it ran (ask_longer checks that) stays answerable for the reply window.
        if row is None or now - parse_iso(row["extend_asked_at"]) > EXTEND_REPLY_WINDOW:
            return None
        return row

    def _rule_extension(self, row, reason: str, now: datetime) -> OutgoingMessage:
        from exemptions.judge import Ruling
        from infractions.judge import is_health_or_safety
        extra = int(row["extend_hours"] or extra_hours(reason) or HEALTH_AUTO_HOURS)
        health = row["category"] == "health" or is_health_or_safety(reason) or is_health_or_safety(row["reason"])
        what = f"more time on a running exemption ({CATEGORIES.get(row['category'], 'something else')}, first asked because: {(row['reason'] or '')[:300]})"
        first = row["extend_reason"] if row["extend_follow_up"] else None          # D213: this message answers the judge's one question
        health = health or is_health_or_safety(first)
        ruling = None
        if self._judge is not None:
            try:
                ruling = self._judge.judge(what=what, length=f"{_hours(extra)} more", reason=reason, earlier=first, health=health, long_health=health)
            except Exception:
                logger.exception("The judge failed on more time for an exemption.")
        if ruling is not None and ruling.ruling is Ruling.UNCLEAR and first is None and ruling.question:
            # D213 (live, 2026-12-15): unclear is one more question, never a decline; the answer is judged together with this reason.
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "UPDATE wear_exemptions SET extend_hours = ?, extend_asked_at = ?, extend_reason = ?, extend_follow_up = ? WHERE id = ? AND status = 'approved'",
                (extra, _iso(now), reason, ruling.question, row["id"])))
            decision("exemptions", "More time on an exemption: one follow-up question asked.", exemption_id=row["id"], question=ruling.question)
            return OutgoingMessage(text=ruling.question)
        granted, said = 0, None
        if ruling is not None and ruling.ruling is Ruling.APPROVE:
            granted, said = extra, ruling.reason or "Approved."
        elif health and ruling is None:
            granted = min(extra, HEALTH_AUTO_HOURS)
            said = f"A health need comes first: {_hours(granted)} more approved while I can't decide the rest."
        elif ruling is not None:
            said = ruling.reason if ruling.ruling is Ruling.DECLINE and ruling.reason else "That isn't specific enough to give you more time."
        vetted = bool(granted) and ruling is not None and ruling.ruling is Ruling.APPROVE
        old_end = parse_iso(row["expires_at"])
        new_end = max(old_end + timedelta(hours=granted), now)    # owner, 2026-12-17: past its end, more time still counts from the old end

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET extend_hours = NULL, extend_asked_at = NULL, extend_reason = NULL, extend_follow_up = NULL, "
                              "expires_at = ?, hours = COALESCE(hours, 0) + ?, "
                              "overdue_notified_at = CASE WHEN ? > 0 THEN NULL ELSE overdue_notified_at END, "     # D217: the new end warns again
                              "extension_vetted_at = CASE WHEN ? THEN ? ELSE extension_vetted_at END "              # D235: judged on a stated reason
                              "WHERE id = ? AND status = 'approved' AND extend_asked_at IS NOT NULL",
                              (_iso(new_end), granted, granted, int(vetted), _iso(now), row["id"])).rowcount == 1
            if done and granted:
                write_event(tx, DomainEvent(event_type="exemptions.exemption_extended", source_module="exemptions", occurred_at=now,
                                            payload={"exemption_id": row["id"], "user_id": row["user_id"], "hours": granted, "expires_at": _iso(new_end)}))
            if done and self._owner and self._owner != row["user_id"]:
                enqueue_in_transaction(tx, user_id=self._owner, kind="exemption_request", dedupe_key=f"exemption:extended:{row['id']}:{_iso(now)}", now=now,
                                       immediate=True, text=f"{'More time approved' if granted else 'More time declined'}: {_hours(extra)} on a running exemption. {said or ''}")
            return done

        if ruling is None and not health:
            decision("exemptions", "More time on an exemption could not be judged now.", exemption_id=row["id"])
            return OutgoingMessage(text=f"I can't decide that right now. Your exemption still ends at {self._clock(old_end, now)}; ask again in a little while. {SAFETY_LINE}")
        if not apply_transition(self._core, write=write):
            return OutgoingMessage(text="That was already decided.")
        decision("exemptions", f"More time on an exemption {'approved' if granted else 'declined'}.", exemption_id=row["id"], hours=granted, reason=said)
        if granted:
            return OutgoingMessage(text=f"{said} Your exemption now ends at {self._clock(new_end, now)}.", actions=self._back_button(row["id"]))
        return OutgoingMessage(text=f"No more time. {said} Your exemption still ends at {self._clock(old_end, now)}. {SAFETY_LINE}")

    def shorten_by_claude(self, exemption_id: str, until: datetime, *, reason: str, now: datetime) -> str | None:
        """D225 (owner, 2026-12-17: "take the exemption right too"): Claude shortens a running NON-health wear exemption on his records. Never a
        health one (category, its words or a health decision), never a hygiene break, never to less than CLAUDE_SHORTEN_NOTICE from now, and
        never longer than it was. He is told the new end and why; the usual relock rules apply from then. None when refused, else the new end."""
        from infractions.judge import is_health_or_safety
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND status = 'approved'", (exemption_id,))
        if row is None or (row["kind"] or "exemption") != "exemption" or not row["expires_at"]:
            return None
        if row["category"] == "health" or is_health_or_safety(row["reason"] or "") or (row["decided_by"] or "") in ("judge_health", "wearer_health"):
            return None
        old_end = parse_iso(row["expires_at"])
        if until < now + CLAUDE_SHORTEN_NOTICE or until >= old_end:
            return None
        why = " ".join((reason or "").split())

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET expires_at = ?, overdue_notified_at = NULL WHERE id = ? AND status = 'approved' AND expires_at = ?",
                              (_iso(until), exemption_id, row["expires_at"])).rowcount == 1
            if done:
                write_event(tx, DomainEvent(event_type="exemptions.exemption_shortened", source_module="exemptions", occurred_at=now,
                                            payload={"exemption_id": exemption_id, "user_id": row["user_id"], "was": row["expires_at"], "expires_at": _iso(until), "by": "claude"}))
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:shortened:{exemption_id}:{_iso(now)}",
                                       now=now, immediate=True,
                                       text=f"Claude shortened your exemption: it now ends at {self._clock(until, now)}, and you relock by then. {why}".strip())
            return done

        if not apply_transition(self._core, write=write):
            return None
        decision("exemptions", "Claude shortened an exemption.", exemption_id=exemption_id, was=row["expires_at"], expires_at=_iso(until), reason=why)
        return _iso(until)

    def extend_by_claude(self, exemption_id: str, until: datetime, *, reason: str, now: datetime) -> str | None:
        """D226 (owner, 2026-12-17: "Take the right to also make the exemption longer"): Claude moves a running wear exemption's end later on
        his records (health ones too; never a hygiene break), by at most CLAUDE_EXTEND_MAX past its current end. Not because he asked: that is
        `ask_longer` and the judge. He is told the new end and why. None when refused, else the new end."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM wear_exemptions WHERE id = ? AND status = 'approved'", (exemption_id,))
        if row is None or (row["kind"] or "exemption") != "exemption" or not row["expires_at"]:
            return None
        old_end = parse_iso(row["expires_at"])
        if until <= max(old_end, now) or until > max(old_end, now) + CLAUDE_EXTEND_MAX:
            return None
        why = " ".join((reason or "").split())
        added = int((until - old_end).total_seconds() // 3600)

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE wear_exemptions SET expires_at = ?, hours = COALESCE(hours, 0) + ?, overdue_notified_at = NULL, extension_vetted_at = ? "
                              "WHERE id = ? AND status = 'approved' AND expires_at = ?",
                              (_iso(until), max(added, 0), _iso(now), exemption_id, row["expires_at"])).rowcount == 1
            if done:
                write_event(tx, DomainEvent(event_type="exemptions.exemption_extended", source_module="exemptions", occurred_at=now,
                                            payload={"exemption_id": exemption_id, "user_id": row["user_id"], "hours": max(added, 0), "expires_at": _iso(until), "by": "claude"}))
                enqueue_in_transaction(tx, user_id=row["user_id"], kind="exemption_decision", dedupe_key=f"exemption:claude_extended:{exemption_id}:{_iso(now)}",
                                       now=now, immediate=True,
                                       text=f"Claude gave your exemption more time: it now ends at {self._clock(until, now)}. {why}".strip())
            return done

        if not apply_transition(self._core, write=write):
            return None
        decision("exemptions", "Claude extended an exemption.", exemption_id=exemption_id, was=row["expires_at"], expires_at=_iso(until), reason=why)
        return _iso(until)

    def _clock(self, at: datetime, now: datetime) -> str:
        if self.local_zone is None:
            return at.strftime("%H:%M UTC")
        local = at.astimezone(self.local_zone)
        return local.strftime("%H:%M") if local.date() == now.astimezone(self.local_zone).date() else local.strftime("%a %H:%M")
