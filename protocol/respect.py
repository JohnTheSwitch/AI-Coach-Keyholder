"""
protocol/respect.py

D186 (owner, 2026-12-11/12, after calling his keyholder a name: "I don't like that I could speak to my mistress like that"; then "Yes, I want you to add this
rule"). The owner's rule, his only:

1. An insult aimed at the keyholder (conversation_engine/insults.py: clear cases only) opens an incident: she doesn't talk until he apologises in his own words.
   Until then every message that would reach the conversation gets only "Apologise first." Everything that works before the conversation works as always:
   commands, buttons, the stop word, task reports, check-ins (they are recorded before this), explanations, exemptions, lines.
2. Another insult within REPEAT_WITHIN of the last one: the same, and lines ("respect.repeated" -> lines/service.py, LINES_WARNING).
3. More insults within OUTBURST of the one that opened an incident are the same outburst, not another incident.
4. Health, safety and a hard moment always reach the conversation and never count (philosophy 2.19, 3.9).
5. An apology (insults.apologises) ends every open incident; the model accepts it, briefly.

Owns `respect_incidents` (migration 126). Every check is code; no model decides anything here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from conversation_engine.drafts import unwell
from conversation_engine.insults import apologises, insults_keyholder
from infrastructure.database import Database as CoreDatabase, Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from protocol.service import mentions_safety

__all__ = ["RespectRule", "Verdict", "RESPECT_GROUP", "REPEAT_WITHIN", "OUTBURST", "FIRST", "REPEATED", "APOLOGISE_FIRST", "ACCEPT_NOTE"]

logger = logging.getLogger("ai_coach_keyholder.protocol")

RESPECT_GROUP = "RESPECT"                       # lines/service.py: the sentence for these lines
REPEAT_WITHIN = timedelta(days=7)
OUTBURST = timedelta(minutes=10)
FIRST = "Nobody speaks to me like that. Apologise, in your own words. Until you do, I don't talk with you."
REPEATED = ("Nobody speaks to me like that, and it's the second time this week, so you owe me lines as well. Apologise, in your own words. "
            "Until you do, I don't talk with you.")
REPEATED_NO_LINES = ("Nobody speaks to me like that, and it's the second time this week. Apologise, in your own words. Until you do, I don't talk "
                     "with you.")
APOLOGISE_FIRST = "Apologise first."
ACCEPT_NOTE = ("The user has just apologised for insulting you. Accept it in one or two calm sentences, without a lecture and without a pet name; then it "
               "is over and you are yourself again.")


@dataclass(frozen=True)
class Verdict:
    reply: str | None = None            # a fixed reply that ends the turn
    note: str | None = None             # or a note for the model's reply


class RespectRule:
    def __init__(self, core: CoreDatabase, *, user_id: str, lines_on: Callable[[Transaction], bool] = lambda tx: True) -> None:
        """`lines_on(tx)`: the wearer's "lines" switch, read in the same transaction (features/)."""
        self._core, self.user_id, self._lines_on = core, user_id, lines_on

    def before_model(self, user_id: str, text: str, now: datetime) -> Verdict | None:
        """Called for a message that would go to the conversation. None: it goes on as usual. Never raises."""
        if user_id != self.user_id or not isinstance(text, str) or not text.strip():
            return None
        try:
            return self._decide(text.strip(), now)
        except Exception:
            logger.exception("The respect rule failed; the message goes on as usual.")
            return None

    def _decide(self, text: str, now: datetime) -> Verdict | None:
        if mentions_safety(text) or unwell(text):
            return None                                             # health, safety, a hard moment: always heard, never counted
        if insults_keyholder(text):
            return Verdict(reply=apply_transition(self._core, write=lambda tx, _s: self._insulted(tx, now)))
        if not self.owed():
            return None
        if apologises(text):
            apply_transition(self._core, write=lambda tx, _s: self._apologised(tx, now))
            return Verdict(note=ACCEPT_NOTE)
        return Verdict(reply=APOLOGISE_FIRST)

    def _insulted(self, tx: Transaction, now: datetime) -> str:
        last = tx.fetch_one("SELECT id, said_at, apologised_at FROM respect_incidents WHERE user_id = ? ORDER BY said_at DESC, rowid DESC LIMIT 1",
                            (self.user_id,))
        if last is not None and last["apologised_at"] is None and now - _parse_iso(last["said_at"]) < OUTBURST:
            return APOLOGISE_FIRST                                  # the same outburst
        repeated = last is not None and now - _parse_iso(last["said_at"]) <= REPEAT_WITHIN
        incident_id = str(uuid.uuid4())
        tx.execute("INSERT INTO respect_incidents (id, user_id, said_at, repeated) VALUES (?, ?, ?, ?)", (incident_id, self.user_id, _iso(now), int(repeated)))
        write_event(tx, DomainEvent(event_type="respect.repeated" if repeated else "respect.insulted", source_module="protocol", occurred_at=now,
                                    payload={"incident_id": incident_id, "rule_group_id": RESPECT_GROUP}))
        decision("protocol", "An insult to the keyholder: the conversation waits for an apology." + (" Lines, the second within 7 days." if repeated else ""),
                 incident_id=incident_id)
        if not repeated:
            return FIRST
        return REPEATED if self._lines_on(tx) else REPEATED_NO_LINES

    def _apologised(self, tx: Transaction, now: datetime) -> None:
        tx.execute("UPDATE respect_incidents SET apologised_at = ? WHERE user_id = ? AND apologised_at IS NULL", (_iso(now), self.user_id))
        write_event(tx, DomainEvent(event_type="respect.apologised", source_module="protocol", occurred_at=now, payload={}))
        decision("protocol", "He apologised; the conversation goes on.")

    def owed(self) -> bool:
        """Read-only: an insult waits for its apology."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM respect_incidents WHERE user_id = ? AND apologised_at IS NULL", (self.user_id,)) is not None
