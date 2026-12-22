"""
effects/service.py

The effects record (owner, 2026-12-20, policy 2: "what would push me most to workout more or behave better is seeing directly how my
decisions effect things"; approved the same day with "yes to all 4": the bot may show the direction of a Trust area, never a number, and
may name token changes unasked).

1. The question it answers: what did each of his choices lead to?
2. State it owns: `effect_lines` (migration 137), written only here.
3. Interpretation: none of its own. It records consequences other modules already decided (a warning, lines, a penalty window, a Trust
   area moving, a day's tokens), each with its cause, and tells him once per cause in one line: "Orgasm while caged confirmed -> Warning
   . +20 lines . Routine Trust falling".
4. Read API: `get_effects_between(core, user_id, start, end)` (for the evening summary and the weekly chart).
5. Events: `effects.recorded`, `effects.told`.
6. It never decides, changes or adds a consequence, never shows a Trust number or the release hour.
7. No timeout-bearing state: an untold line is told by the next `tick`; a cause with nothing to tell is closed silently after a day.

Owner only for now: other wearers did not approve Trust directions or token lines.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback, log_pass_failure
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["EffectsRecord", "get_effects_between", "SETTLE", "NEAR"]

logger = logging.getLogger(__name__)

SETTLE = timedelta(minutes=2)       # a cause's effects arrive within moments of each other; its line waits until they have settled
NEAR = timedelta(minutes=10)        # an effect without a named cause (a Trust area moving, a longer window) belongs to the nearest cause
QUIET_AFTER = timedelta(days=1)     # a cause with nothing to tell is closed silently

INCIDENT_NAMES = {
    "HYGIENE_MISUSE": "Hygiene opening misused", "CHECKIN_MISSED_FIRST": "Check-in missed", "CHECKIN_INSUFFICIENT": "Check-in not enough",
    "CHECKIN_REPEATED_NONCOMPLIANCE": "Check-ins missed again", "DETECTION_UNANSWERED": "Question left unanswered",
    "EXEMPTION_OVERRIDE": "Exemption overridden", "FALSE_REPORT": "False report", "RELEASE_WINDOW_OVERRUN": "Release window overrun",
    "HYGIENE_PICTURE_MISSING": "Relock photo missing", "HYGIENE_LATE_SHORT": "Late relock", "CAGED_ORGASM": "Orgasm while caged",
    "OBEDIENCE_TASK_MISSED": "Task missed", "SUPERVISION_ABANDONED": "Supervision abandoned", "STATUS_REPORT_LATE": "Status report late",
    "CHASTER_SETTINGS_TAMPERED": "Chaster settings changed", "LOCK_RENEWAL_DELAYED": "Relock delayed",
    "EPISTEMIC_MISREPRESENTATION": "Misleading claim", "SYSTEM_TAMPERING": "System tampering", "FALSE_HEALTH_CLAIM": "False health claim",
}
TRUST_NAMES = {"routine": "Routine", "honesty": "Honesty", "hygiene": "Hygiene", "supervision": "Supervision"}
TRUST_MOVE = 0.005                  # smaller moves are not worth a line
# What moved a Trust area (trust_domain.recalculated "triggered_by"): an incident's fall joins that incident's line, a clean streak's rise
# joins the day's line, and these are causes of their own. Check-ins move it every few hours by a little, so they are left out.
TRUST_CAUSES = {"hygiene_opening": "Relocked on time", "obedience_task": "Task done", "honest_task": "Honest about a task",
                "honest_week": "An honest week", "owned_up": "You owned up", "incident_withdrawn": "Incident withdrawn"}
TRUST_NEAR = {"incident": "incident", "hygiene_misuse": "incident", "clean_streak": "day"}
# The order effects are told in.
_ORDER = ("ratchet", "Warning", "+", " min ", "Penalty window", "no toy", "release token", "milestone", "clean streak", "training streak", "Trust")


def get_effects_between(core: CoreDatabase, user_id: str, start: datetime, end: datetime) -> list[dict]:
    """Read-only: (cause_key, cause_text, effect_text, occurred_at) of the effects in [start, end), oldest first; causes without effects left out."""
    with core.transaction() as tx:
        rows = tx.fetch_all(
            "SELECT e.cause_key, e.effect_text, e.occurred_at, "
            "(SELECT c.cause_text FROM effect_lines c WHERE c.cause_key = e.cause_key AND c.cause_text IS NOT NULL LIMIT 1) AS cause_text "
            "FROM effect_lines e WHERE e.user_id = ? AND e.effect_text IS NOT NULL AND e.occurred_at >= ? AND e.occurred_at < ? "
            "ORDER BY e.occurred_at, e.id", (user_id, _iso(start), _iso(end)))
    return [dict(r) for r in rows]


_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class _Sub:
    """A second effect from the same event: its own source id, so both are kept."""
    def __init__(self, event, part: str) -> None:
        self.id, self.occurred_at, self.payload = f"{event.id}:{part}", event.occurred_at, event.payload


def _short_day(local: str | None) -> str:
    if not local:
        return "a coming day"
    return f"{int(local[8:10])} {_MONTHS[int(local[5:7]) - 1]}"


def _next_milestone(t: int) -> int:
    from system.daily_evaluation import MILESTONE_EVERY, MILESTONES
    return next((m for m in sorted(MILESTONES) if m > t), (t // MILESTONE_EVERY + 1) * MILESTONE_EVERY)


def _tokens(value) -> str:
    v = float(value)
    return f"{v:g}" if v == int(v) else f"{v:.2f}".rstrip("0")


class EffectsRecord:
    def __init__(self, core: CoreDatabase, *, user_id: str, owed_lines=None) -> None:
        """`owed_lines() -> int | None`: how many lines he still owes (lines.get_lines_owed), for the line after a finished set."""
        self._core = core
        self.user_id = user_id
        self._owed = owed_lines

    # ------------------------------------------------------------------ recording (outbox consumers)

    def consumers(self) -> dict:
        return {
            "incident.confirmation_changed": self._incident,
            "penalty_warning.recorded": lambda tx, e: self._on_incident(tx, e, "Warning"),
            "lines.assigned": self._lines,
            "lines.grown": self._grown,
            "lines.completed": self._lines_done,
            "penalty_window.started": self._window,
            "penalty_window.extended": lambda tx, e: self._add(tx, e, cause_key=f"near-incident:{e.id}", effect="Penalty window longer"),
            "trust_domain.recalculated": self._trust,
            "daily_evaluation.completed": self._day,
            "punishments.chosen": self._chosen,                                   # D253
            "ratchet.week_decided": self._ratchet,                                # D254
            "training_only.ended": self._training_only,                           # D255
            "punishments.toy_free_day": lambda tx, e: self._on_incident(tx, e, f"no toy sessions on {_short_day(e.payload.get('local_date'))}"),
        }

    def _training_only(self, tx: Transaction, event) -> None:
        """D255: what the unlocked stretch did."""
        p = event.payload
        key = f"training_only:{p.get('period_id')}"
        given, verified = int(p.get("sessions") or 0), int(p.get("verified") or 0)
        self._add(tx, event, cause_key=key, cause="Training only (unlocked)")
        self._add(tx, event, cause_key=key, effect=f"{verified} of {given} sessions done" if given else "no session was due")
        if p.get("window_frozen"):
            self._add(tx, _Sub(event, "window"), cause_key=key, effect="the penalty window waited and runs again now")

    def _ratchet(self, tx: Transaction, event) -> None:
        """D254: the week and what it did to the ratchet."""
        p = event.payload
        key = f"ratchet:{p.get('week_start')}"
        kind = "add week" if p.get("kind") == "add" else "rest week"
        self._add(tx, event, cause_key=key, cause=f"Week {p.get('span')} ({kind}): {'clean' if p.get('clean') else 'not clean'}")
        after, change = int(p.get("level_after") or 0), int(p.get("change") or 0)
        if not p.get("counted"):
            effect = f"it didn't count (no lock all week); ratchet stays at {after}/8"
        elif change > 0:
            effect = f"ratchet step {after} added: {p.get('step')} (now {after}/8)"
        elif change < 0:
            effect = f"ratchet step {after + 1} removed: no more {p.get('step')} (now {after}/8)"
        else:
            effect = f"ratchet stays at {after}/8"
        self._add(tx, event, cause_key=key, effect=effect)
        why = []
        if p.get("serious"):
            why.append(f"{p['serious']} serious incident{'s' if p['serious'] > 1 else ''}")
        if p.get("minor"):
            why.append(f"{p['minor']} minor")
        if not p.get("training_ok"):
            why.append("training not all done")
        if why and not p.get("clean"):
            self._add(tx, _Sub(event, "why"), cause_key=key, effect=", ".join(why))

    def _chosen(self, tx: Transaction, event) -> None:
        p = event.payload
        if p.get("kind") in ("kneel", "corner"):
            self._on_incident(tx, event, f"{p.get('minutes')} min {'kneeling' if p['kind'] == 'kneel' else 'corner time'}")

    def _add(self, tx: Transaction, event, *, cause_key: str, cause: str | None = None, effect: str | None = None) -> None:
        if tx.execute("INSERT OR IGNORE INTO effect_lines (id, user_id, cause_key, cause_text, effect_text, source_event_id, occurred_at) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?)", (str(uuid.uuid4()), self.user_id, cause_key, cause, effect,
                                                       f"{event.id}:{cause_key}:{'cause' if cause else 'effect'}", _iso(event.occurred_at))).rowcount:
            write_event(tx, DomainEvent(event_type="effects.recorded", source_module="effects", occurred_at=event.occurred_at,
                                        payload={"cause_key": cause_key, "source_event_id": event.id}))

    def _on_incident(self, tx: Transaction, event, effect: str) -> None:
        incident = event.payload.get("incident_id")
        if incident:
            self._add(tx, event, cause_key=f"incident:{incident}", effect=effect)

    def _incident(self, tx: Transaction, event) -> None:
        p = event.payload
        if p.get("new_confirmation") != "confirmed" or not p.get("incident_id"):
            return
        code = str(p.get("rule_group_id") or "")
        name = INCIDENT_NAMES.get(code, code.replace("_", " ").capitalize() or "Incident")
        self._add(tx, event, cause_key=f"incident:{p['incident_id']}", cause=f"{name} confirmed")

    def _lines(self, tx: Transaction, event) -> None:
        p = event.payload
        key = f"incident:{p['incident_id']}" if p.get("incident_id") else f"near-incident:{event.id}"
        self._add(tx, event, cause_key=key, effect=f"+{int(p.get('required') or 0)} lines")

    def _grown(self, tx: Transaction, event) -> None:
        key = f"grown:{event.id}"
        self._add(tx, event, cause_key=key, cause="No lines written yesterday")
        self._add(tx, event, cause_key=key, effect=f"+{int(event.payload.get('added') or 0)} lines on your oldest set")

    def _lines_done(self, tx: Transaction, event) -> None:
        if not event.payload.get("verified", True):
            return
        self._add(tx, event, cause_key=f"lines:{event.payload.get('line_assignment_id') or event.id}", cause="Set of lines done")

    def _window(self, tx: Transaction, event) -> None:
        ids = event.payload.get("incident_ids") or []
        self._add(tx, event, cause_key=f"incident:{ids[-1]}" if ids else f"near-incident:{event.id}", effect="Penalty window opened")

    def _trust(self, tx: Transaction, event) -> None:
        p = event.payload
        try:
            move = float(p["new_score"]) - float(p["previous_score"])
        except (KeyError, TypeError, ValueError):
            return
        trigger = str(p.get("triggered_by") or "")
        if abs(move) < TRUST_MOVE or (trigger not in TRUST_CAUSES and trigger not in TRUST_NEAR):
            return
        name = TRUST_NAMES.get(str(p.get("domain_id")), str(p.get("domain_id") or "").capitalize())
        effect = f"{name} Trust {'rising' if move > 0 else 'falling'}"            # never the number
        if trigger in TRUST_CAUSES:
            key = f"trust:{event.id}"
            self._add(tx, event, cause_key=key, cause=TRUST_CAUSES[trigger])
            self._add(tx, event, cause_key=key, effect=effect)
        else:
            self._add(tx, event, cause_key=f"near-{TRUST_NEAR[trigger]}:{event.id}", effect=effect)

    def _day(self, tx: Transaction, event) -> None:
        """The day's evaluation: clean or not, a release token it earned, the clean streak. A paused day (plans, vacation) is not told."""
        p = event.payload
        if p.get("paused") or not p.get("local_date"):
            return
        local = str(p["local_date"])
        key = f"day:{local}"
        self._add(tx, event, cause_key=key, cause=f"{int(local[8:10])} {_MONTHS[int(local[5:7]) - 1]}: {'a clean day' if p.get('clean') else 'not a clean day'}")
        earned = int(float(p.get("tokens_earned") or 0))
        if earned > 0:
            self._add(tx, event, cause_key=key, effect=f"+{earned} release token" + ("s" if earned > 1 else ""))
        if p.get("token_waits_for"):                                  # D273: enough points, the workout pair is missing
            self._add(tx, _Sub(event, "token"), cause_key=key, effect=f"your points are ready; the token needs {p['token_waits_for']}")
        if p.get("streak") is not None:
            streak = int(p["streak"])
            if streak > 0:
                text = f"clean streak {streak} {'day' if streak == 1 else 'days'}"
            else:
                before = tx.fetch_one("SELECT effect_text FROM effect_lines WHERE user_id = ? AND cause_key LIKE 'day:%' AND cause_key < ? "
                                      "AND effect_text LIKE 'clean streak%' ORDER BY cause_key DESC LIMIT 1", (self.user_id, key))
                text = "clean streak back to 0" if before is not None and before["effect_text"][13:14].isdigit() else "clean streak still 0"
            self._add(tx, _Sub(event, "streak"), cause_key=key, effect=text)
        if p.get("training_streak") is not None:                     # D251: the training-clean streak and its milestones
            t = int(p["training_streak"])
            bonus = p.get("milestone_bonus")
            self._add(tx, _Sub(event, "training"), cause_key=key, effect=(
                f"milestone: {t} clean days with training (+{_tokens(bonus)} toward a token)" if bonus else
                f"training streak {t} {'day' if t == 1 else 'days'} (next milestone at {_next_milestone(t)})" if t > 0 else "training streak 0"))

    # ------------------------------------------------------------------ telling him

    def _attach(self, tx: Transaction, now: datetime) -> None:
        """An effect without a named cause joins the nearest cause of its kind; with none near, it is closed untold."""
        settled = _iso(now - SETTLE)
        for r in tx.fetch_all("SELECT id, cause_key, occurred_at FROM effect_lines WHERE user_id = ? AND told_at IS NULL "
                              "AND cause_key LIKE 'near-%' AND occurred_at <= ?", (self.user_id, settled)):
            kind = r["cause_key"][5:].split(":", 1)[0]
            at = _parse_iso(r["occurred_at"])
            window = (at - NEAR, at + NEAR) if kind == "incident" else (at - timedelta(hours=1), at + timedelta(hours=1))
            cause = tx.fetch_one(
                "SELECT cause_key FROM effect_lines WHERE user_id = ? AND cause_text IS NOT NULL AND cause_key LIKE ? "
                "AND occurred_at BETWEEN ? AND ? ORDER BY ABS(julianday(occurred_at) - julianday(?)) LIMIT 1",
                (self.user_id, f"{kind}:%", _iso(window[0]), _iso(window[1]), r["occurred_at"]))
            if cause is not None:
                tx.execute("UPDATE effect_lines SET cause_key = ? WHERE id = ?", (cause["cause_key"], r["id"]))
            elif now - at >= NEAR:
                tx.execute("UPDATE effect_lines SET told_at = ? WHERE id = ?", (_iso(now), r["id"]))

    @staticmethod
    def _line(cause: str, effects: list[str]) -> str:
        unique = list(dict.fromkeys(effects))
        if "Penalty window opened" in unique and "Penalty window longer" in unique:
            unique.remove("Penalty window longer")
        rank = lambda e: next((i for i, k in enumerate(_ORDER) if (e.startswith(k) if k in ("Warning", "+", "Penalty window") else k in e)), len(_ORDER))
        return f"**{cause}** \u2192 " + " \u00b7 ".join(sorted(unique, key=rank))

    def tick(self, now: datetime) -> int:
        """Every cause whose effects have settled gets one line. Returns how many lines went out."""
        owed = None
        if self._owed is not None:
            try:
                owed = self._owed()
            except Exception:
                log_fallback(logger, "Owed lines could not be read; a finished set's line is left out.")
                owed = None

        def write(tx: Transaction, _s: object) -> int:
            self._attach(tx, now)
            settled = _iso(now - SETTLE)
            sent = 0
            for c in tx.fetch_all("SELECT cause_key, MAX(occurred_at) AS last, MIN(occurred_at) AS first FROM effect_lines "
                                  "WHERE user_id = ? AND told_at IS NULL AND cause_key NOT LIKE 'near-%' GROUP BY cause_key", (self.user_id,)):
                if c["last"] > settled:
                    continue
                rows = tx.fetch_all("SELECT * FROM effect_lines WHERE cause_key = ? ORDER BY occurred_at, rowid", (c["cause_key"],))
                cause = next((r["cause_text"] for r in rows if r["cause_text"]), None)
                new = [r["effect_text"] for r in rows if r["effect_text"] and r["told_at"] is None]
                if c["cause_key"].startswith("lines:") and owed is not None and not new:
                    new = [f"{owed} lines still owed" if owed else "no lines owed any more"]
                if cause is None and now - _parse_iso(c["first"]) < QUIET_AFTER:
                    continue                                          # its cause may still come (a confirmation after the warning)
                tx.execute("UPDATE effect_lines SET told_at = ? WHERE cause_key = ? AND told_at IS NULL", (_iso(now), c["cause_key"]))
                if cause is None or not new:
                    continue
                small = c["cause_key"].startswith("trust:")          # D250: a Trust area rising for a reason waits for the evening summary
                enqueue_in_transaction(tx, user_id=self.user_id, kind="effects_small" if small else "effects",
                                       dedupe_key=f"effects:{c['cause_key']}:{c['last']}",
                                       text=self._line(cause, new), now=now)
                write_event(tx, DomainEvent(event_type="effects.told", source_module="effects", occurred_at=now,
                                            payload={"cause_key": c["cause_key"], "effects": len(new)}))
                sent += 1
            return sent

        sent = apply_transition(self._core, write=write)
        if sent:
            decision("effects", "Effect lines told.", lines=sent)
        return sent

    async def loop(self, *, now, interval_seconds: float = 60.0) -> None:
        while True:
            try:
                self.tick(now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The effect-lines pass failed; it continues.")
            await asyncio.sleep(interval_seconds)
