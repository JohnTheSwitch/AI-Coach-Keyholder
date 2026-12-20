"""
tease_rewards/service.py

Tease sessions earned by workouts (owner, 2026-12-20, idea 4: "I'm interested in 1 and 4 and we can try them, but I wanna be able to get rid
of it if I don't like it"; designed: "a verified full workout earns a 20-minute Deep Diver tease session, and a short workout earns 10
minutes. You start it with a button within 48 hours."; then "continue until you're done").

1. The question it answers: which tease sessions has he earned, and is one running?
2. State it owns: `tease_rewards` (migration 140), written only here.
3. Interpretation: none; obedience decides what was verified (read through `get_training_outcomes`).
4. Read API: `get_open_rewards(core, user_id, now)`.
5. Events: `tease_rewards.earned`, `tease_rewards.started`, `tease_rewards.ended`, `tease_rewards.expired`.
6. It never runs the toy without his button, never above his own level's profile, and never while `blocked(now)` says so (a day without
   toy sessions, from a punishment). Switch: `tease rewards off` (features).
7. Timeout-bearing state: `expires_at` (48 h); `tick` expires open rewards. A session still "running" after a restart is closed as played.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback, log_pass_failure
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["TeaseRewards", "get_open_rewards", "FULL_MINUTES", "SHORT_MINUTES", "VALID_FOR", "FEATURE"]

logger = logging.getLogger(__name__)

FULL_MINUTES, SHORT_MINUTES = 20, 10     # owner's idea 4 as designed
VALID_FOR = timedelta(hours=48)
LOOK_BACK_DAYS = 2                       # a session verified the next morning still earns
FEATURE = "tease_rewards"


def get_open_rewards(core: CoreDatabase, user_id: str, now: datetime) -> list[dict]:
    """Read-only: the rewards he can still start, oldest first."""
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT id, minutes, expires_at FROM tease_rewards WHERE user_id = ? AND status = 'open' AND expires_at > ? "
                                              "ORDER BY earned_at", (user_id, _iso(now)))]


class TeaseRewards:
    def __init__(self, core: CoreDatabase, *, user_id: str, outcomes, today, toy=None, level=lambda: 0.5, on=lambda: True,
                 blocked=lambda now: False, clock=None, local_clock=None) -> None:
        """`outcomes(start, end) -> {local date: {catalog_key, status, outcome}}` (obedience.get_training_outcomes); `today(now) -> date`;
        `toy`: toy_control.session.ToySessions; `level()`: his own level; `on()`: the feature switch; `blocked(now)`: a day without toy
        sessions; `clock()`: now, for the toy's own thread; `local_clock(dt) -> "HH:MM"`."""
        self._core, self.user_id = core, user_id
        self._outcomes, self._today, self.toy, self._level, self._on, self._blocked = outcomes, today, toy, level, on, blocked
        self._clock = clock
        self._local = local_clock or (lambda dt: dt.strftime("%H:%M UTC"))

    # ------------------------------------------------------------------ earning

    def tick(self, now: datetime) -> int:
        """Grants a reward for every verified session of the last days that has none yet, and expires old ones. Returns how many were granted."""
        try:
            on = self._on()
        except Exception:
            log_fallback(logger, "The tease-rewards switch could not be read; counted as on.")
            on = True
        day = self._today(now)
        found = self._outcomes((day - timedelta(days=LOOK_BACK_DAYS)).isoformat(), day.isoformat()) if on else {}
        verified = [(d, o["catalog_key"]) for d, o in found.items() if o.get("status") == "passed" and o.get("outcome") == "verified"]

        def write(tx: Transaction, _s: object) -> int:
            for r in tx.fetch_all("SELECT id FROM tease_rewards WHERE user_id = ? AND status = 'open' AND expires_at <= ?", (self.user_id, _iso(now))):
                tx.execute("UPDATE tease_rewards SET status = 'expired', ended_at = ? WHERE id = ?", (_iso(now), r["id"]))
                write_event(tx, DomainEvent(event_type="tease_rewards.expired", source_module="tease_rewards", occurred_at=now, payload={"tease_reward_id": r["id"]}))
            granted = 0
            for local_date, key in sorted(verified):
                minutes = SHORT_MINUTES if str(key).startswith("training:short:") else FULL_MINUTES
                rid = str(uuid.uuid4())
                if not tx.execute("INSERT OR IGNORE INTO tease_rewards (id, user_id, source_key, minutes, earned_at, expires_at, status) "
                                  "VALUES (?, ?, ?, ?, ?, ?, 'open')", (rid, self.user_id, f"{local_date}:{key}", minutes, _iso(now),
                                                                         _iso(now + VALID_FOR))).rowcount:
                    continue
                write_event(tx, DomainEvent(event_type="tease_rewards.earned", source_module="tease_rewards", occurred_at=now,
                                            payload={"tease_reward_id": rid, "minutes": minutes, "local_date": local_date}))
                enqueue_in_transaction(
                    tx, user_id=self.user_id, kind="tease_reward", dedupe_key=f"tease_reward:{rid}", now=now,
                    text=(f"Workout verified \u2192 you earned a {minutes}-minute tease session with your Deep Diver. Start it when you're alone "
                          f"and it's in, before {self._local(now + VALID_FOR)}. I decide how strong; you don't finish."),
                    actions=(ActionSpec(action_id=f"tease:start:{rid}", label=f"Start it ({minutes} min)", style="success"),))
                granted += 1
            return granted

        granted = apply_transition(self._core, write=write)
        if granted:
            decision("tease_rewards", "Tease sessions earned by verified workouts.", count=granted)
        return granted

    # ------------------------------------------------------------------ playing

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime):
        if user_id != self.user_id:
            return "That button isn't for you."
        if action == "start":
            return self._start(row_id, now)
        if action == "pause":
            return self._buttons("Paused. Continue when you're ready.", row_id, paused=True) if self.toy is not None and self.toy.pause() else "Nothing is running."
        if action == "go":
            return self._buttons("Going on.", row_id) if self.toy is not None and self.toy.resume() else "Nothing is paused."
        if action == "stop":
            return "Stopped." if self.toy is not None and self.toy.stop() else "Nothing is running."
        return "That button isn't for you."

    @staticmethod
    def _buttons(text: str, row_id: str, *, paused: bool = False) -> OutgoingMessage:
        first = ActionSpec(action_id=f"tease:go:{row_id}", label="Continue") if paused else ActionSpec(action_id=f"tease:pause:{row_id}", label="Pause")
        return OutgoingMessage(text=text, actions=(first, ActionSpec(action_id=f"tease:stop:{row_id}", label="Stop")))

    def _start(self, row_id: str, now: datetime):
        try:
            on, blocked = self._on(), self._blocked(now)
        except Exception:
            log_fallback(logger, "Whether a tease session may start could not be read; it waits.")
            return "I can't check that right now. Try again in a minute."
        if not on:
            return "Tease rewards are switched off."
        if blocked:
            return "No toy sessions today: that's part of your punishment. It keeps until it expires."
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM tease_rewards WHERE id = ? AND user_id = ?", (row_id, self.user_id))
        if row is None or row["status"] != "open":
            return "That session was already used." if row is not None and row["status"] in ("running", "played") else "That one has expired."
        if _parse_iso(row["expires_at"]) <= now:
            return "That one has expired."
        if self.toy is None:
            return "The toy isn't connected to this bot."

        def mark(status: str, at: datetime) -> None:
            def write(tx: Transaction, _s: object) -> None:
                if status == "running":
                    changed = tx.execute("UPDATE tease_rewards SET status = 'running', started_at = ? WHERE id = ? AND status = 'open'", (_iso(at), row_id)).rowcount
                    event = "tease_rewards.started"
                elif status == "played":
                    changed = tx.execute("UPDATE tease_rewards SET status = 'played', ended_at = ? WHERE id = ? AND status = 'running'", (_iso(at), row_id)).rowcount
                    event = "tease_rewards.ended"
                else:                                            # the toy could not be reached: the reward stays open
                    changed = tx.execute("UPDATE tease_rewards SET status = 'open', started_at = NULL WHERE id = ? AND status = 'running'", (row_id,)).rowcount
                    event = None
                if changed and event:
                    write_event(tx, DomainEvent(event_type=event, source_module="tease_rewards", occurred_at=at, payload={"tease_reward_id": row_id}))
            apply_transition(self._core, write=write)

        at = lambda: self._clock() if self._clock is not None else now
        mark("running", now)
        if not self.toy.start(float(row["minutes"]), "alone", profile="tease", base=self._level(),
                              on_done=lambda: mark("played", at()), on_problem=lambda _t: mark("open", at())):
            mark("open", now)
            return "The toy is already running."
        decision("tease_rewards", "A tease session started.", tease_reward_id=row_id, minutes=row["minutes"])
        return self._buttons(f"Running your {row['minutes']}-minute tease session. I decide how strong and when. Hands off.", row_id)

    def recover(self, now: datetime) -> int:
        """Startup: a session left 'running' by a restart counts as played (the toy always stops when the bot does)."""
        def write(tx: Transaction, _s: object) -> int:
            rows = tx.fetch_all("SELECT id FROM tease_rewards WHERE user_id = ? AND status = 'running'", (self.user_id,))
            for r in rows:
                tx.execute("UPDATE tease_rewards SET status = 'played', ended_at = ? WHERE id = ?", (_iso(now), r["id"]))
                write_event(tx, DomainEvent(event_type="tease_rewards.ended", source_module="tease_rewards", occurred_at=now, payload={"tease_reward_id": r["id"]}))
            return len(rows)
        return apply_transition(self._core, write=write)

    async def loop(self, *, now, interval_seconds: float = 300.0) -> None:
        while True:
            try:
                await asyncio.to_thread(self.tick, now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The tease-rewards pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
