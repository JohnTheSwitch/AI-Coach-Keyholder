"""
punishments/service.py

Punishments the keyholder chooses (owner, 2026-12-20, idea 1 as a trial he can switch off; the replay's conclusions: "kneeling and corner
time only for warnings", "one day without toy sessions per penalty window, never more than 3 in a row"; then "continue until you're done").

1. The question it answers: for this incident, which punishment did the keyholder choose?
2. State it owns: `punishment_choices`, `toy_free_days` (migration 141), written only here.
3. Interpretation: the choice. A Warning gets 20 lines, 10 minutes kneeling or 10 minutes corner time, never the same kind as the
   previous Warning. A penalty window keeps its 40 lines and adds one day without toy sessions.
4. API: `choose_for_warning_in_transaction` (called by lines inside its own consumer, so lines are only assigned when the choice is lines),
   `toy_free_in_transaction` (same, for a window), `get_toy_free(core, user_id, local_date)`.
5. Events: `punishments.chosen`, `punishments.toy_free_day`.
6. It never adds lock time, never uses pain, never chooses swats, never touches the plug-for-lines path (a punishment itself), and never
   takes away anything health needs. Kneeling and corner time photos show no face. Switch: `chosen punishments off` (features): new
   incidents get plain lines again; what was already chosen stays.
7. Timeout-bearing state: none. A chosen posture whose task is not planned yet is planned by the next `tick`.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import date, datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_pass_failure
from infrastructure.time_format import iso as _iso
from notifications.queue import enqueue_in_transaction

__all__ = ["Punishments", "get_toy_free", "WARNING_KINDS", "POSTURE_MINUTES", "MAX_TOY_FREE_IN_A_ROW", "FEATURE", "TASK_TEXT"]

logger = logging.getLogger(__name__)

FEATURE = "chosen_punishments"
WARNING_KINDS = ("lines", "kneel", "corner")
POSTURE_MINUTES = 10
MAX_TOY_FREE_IN_A_ROW = 3
TASK_TEXT = {
    "kneel": (f"Kneel for {POSTURE_MINUTES} minutes, back straight, hands on your thighs, a phone timer running. Photo at the end, from behind "
              "or below the neck, with the timer showing it."),
    "corner": (f"Stand in a corner for {POSTURE_MINUTES} minutes, nose to the wall, hands behind your back, a phone timer running. Photo at "
               "the end from behind, with the timer showing it."),
}
_NAMES = {"kneel": "kneeling", "corner": "corner time"}


def get_toy_free(core: CoreDatabase, user_id: str, local_date: str) -> bool:
    """Read-only: is this local day one without toy sessions?"""
    with core.transaction() as tx:
        return tx.fetch_one("SELECT 1 FROM toy_free_days WHERE user_id = ? AND local_date = ?", (user_id, local_date)) is not None


class Punishments:
    def __init__(self, core: CoreDatabase, *, user_id: str, today, on_in_transaction=lambda tx: True, plan_task=None, rng=None) -> None:
        """`today(now) -> date`; `on_in_transaction(tx)`: the feature switch, read in the caller's transaction; `plan_task(day, kind, text,
        now) -> task id | None` (obedience.plan_punishment_task)."""
        self._core, self.user_id, self._today = core, user_id, today
        self._on = on_in_transaction
        self._plan = plan_task
        self._rng = rng

    # ------------------------------------------------------------------ deciding (inside the lines consumer's transaction)

    def choose_for_warning_in_transaction(self, tx: Transaction, incident_id: str, now: datetime) -> str:
        """The kind for this Warning: "lines" (lines assigns them as before) or a posture. Recorded once; a second call returns the first choice."""
        got = tx.fetch_one("SELECT kind FROM punishment_choices WHERE incident_id = ?", (incident_id,))
        if got is not None:
            return got["kind"]
        if not self._on(tx):
            return "lines"
        last = tx.fetch_one("SELECT kind FROM punishment_choices WHERE user_id = ? ORDER BY chosen_at DESC, rowid DESC LIMIT 1", (self.user_id,))
        options = [k for k in WARNING_KINDS if last is None or k != last["kind"]]
        kind = (self._rng or random.Random(incident_id)).choice(options)
        minutes = None if kind == "lines" else POSTURE_MINUTES
        tx.execute("INSERT INTO punishment_choices (incident_id, user_id, kind, minutes, chosen_at) VALUES (?, ?, ?, ?, ?)",
                   (incident_id, self.user_id, kind, minutes, _iso(now)))
        write_event(tx, DomainEvent(event_type="punishments.chosen", source_module="punishments", occurred_at=now,
                                    payload={"incident_id": incident_id, "kind": kind, "minutes": minutes}))
        if kind != "lines":
            enqueue_in_transaction(tx, user_id=self.user_id, kind="punishment", dedupe_key=f"punishment:{incident_id}", now=now,
                                   text=(f"This time your keyholder chose {POSTURE_MINUTES} minutes of {_NAMES[kind]} instead of lines. It comes as a "
                                         "task in your free time, with a timer and a photo at the end (no face)."))
        decision("punishments", "The keyholder chose a punishment for a Warning.", incident_id=incident_id, kind=kind)
        return kind

    def toy_free_in_transaction(self, tx: Transaction, incident_id: str, now: datetime) -> str | None:
        """A penalty window: the next day without toy sessions, never more than MAX_TOY_FREE_IN_A_ROW in a row. Returns its date (None: off, or recorded)."""
        if not self._on(tx) or tx.fetch_one("SELECT 1 FROM toy_free_days WHERE user_id = ? AND incident_id = ?", (self.user_id, incident_id)):
            return None
        banned = {r["local_date"] for r in tx.fetch_all("SELECT local_date FROM toy_free_days WHERE user_id = ?", (self.user_id,))}
        d = self._today(now) + timedelta(days=1)
        while True:
            run = 0
            while (d - timedelta(days=run + 1)).isoformat() in banned:
                run += 1
            if d.isoformat() not in banned and run < MAX_TOY_FREE_IN_A_ROW:
                break
            d += timedelta(days=1)
        tx.execute("INSERT INTO toy_free_days (user_id, local_date, incident_id, created_at) VALUES (?, ?, ?, ?)",
                   (self.user_id, d.isoformat(), incident_id, _iso(now)))
        write_event(tx, DomainEvent(event_type="punishments.toy_free_day", source_module="punishments", occurred_at=now,
                                    payload={"incident_id": incident_id, "local_date": d.isoformat()}))
        decision("punishments", "A day without toy sessions for a penalty window.", incident_id=incident_id, day=d.isoformat())
        return d.isoformat()

    # ------------------------------------------------------------------ the posture task

    def tick(self, now: datetime) -> int:
        """Plans every chosen posture that has no task yet. Returns how many were planned."""
        if self._plan is None:
            return 0
        from trust_manager.repository import get_withdrawn_incidents_in_transaction
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT incident_id, kind FROM punishment_choices WHERE user_id = ? AND kind != 'lines' "
                                                  "AND task_id IS NULL ORDER BY chosen_at", (self.user_id,))]
            gone = set(get_withdrawn_incidents_in_transaction(tx, [r["incident_id"] for r in rows])) if rows else set()
        rows = [r for r in rows if r["incident_id"] not in gone]            # a withdrawn incident's posture is never planned
        planned = 0
        for r in rows:
            task_id = self._plan(self._today(now), r["kind"], TASK_TEXT[r["kind"]], now)
            if task_id is None:
                continue
            apply_transition(self._core, write=lambda tx, _s, r=r, t=task_id: tx.execute(
                "UPDATE punishment_choices SET task_id = ? WHERE incident_id = ? AND task_id IS NULL", (t, r["incident_id"])))
            planned += 1
        return planned

    def blocked(self, now: datetime) -> bool:
        """For tease rewards: today is a day without toy sessions."""
        return get_toy_free(self._core, self.user_id, self._today(now).isoformat())

    async def loop(self, *, now, interval_seconds: float = 120.0) -> None:
        while True:
            try:
                self.tick(now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The punishments pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
