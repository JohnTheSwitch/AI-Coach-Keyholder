"""
weekly_review/service.py

The weekly review (owner, 2026-11-13; roadmap slice 5; migration 065). On Sunday from SEND_AT local the wearer gets the week in plain facts:
commitments kept / partly / not kept / reported outside their time, spot checks, check-ins answered and tokens earned. Written by code from
stored facts: no model, no Trust scores, nothing that judges. It goes through the notification queue (so never into quiet hours).

- The week is the local Monday to Sunday. Commitments and spot checks count for all seven days; check-ins and tokens come from the daily
  evaluations, which exist only for days that are over, so they cover Monday to Saturday and the message says so.
- A Sunday inside a vacation gets no review (recorded as `vacation`, so it is not sent later that evening).
- Each week is decided once (`weekly_reviews`). A missed Sunday (the bot was down) is not sent on Monday.
- `weekly review off` stops it; no settings row means on.

Reads other modules only through the readers it is given (`Ports`), which the composition layer wires to their owners' `get_*` functions.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from application.models import EmbedSpec
from notifications.queue import enqueue_in_transaction

logger = logging.getLogger("ai_coach_keyholder.weekly_review")

__all__ = ["WeeklyReview", "Ports", "WeekFacts", "render_week", "SEND_AT"]

RECOVERY_HOURS = 2.0                                      # = recovery_tasks.service.CREDIT_HOURS (a test keeps them equal)
# D115 (owner, 2026-12-05, "Both"): the Sunday review shows training (the last TRAINING_WEEKS weeks) and sleep (the week's nights) as charts,
# and says the same in its text. Never the Trust score, the token pool or anything about the release.
TRAINING_WEEKS = 6
MAIN_LIFTS = ("squat", "bench", "deadlift", "rdl", "pullups", "incline", "cable_row")
SEND_AT = time(19, 0)                                     # owner, 2026-11-13 (roadmap slice 5): Sunday at 19:00 local
OFF_HINT = "`weekly review off` stops this message."
_STATUS_KEYS = {"kept": "kept", "partly": "partly", "not_kept": "not_kept", "lapsed": "unanswered", "open": "open"}
_CHECK_KEYS = {"passed": "checks_passed", "failed": "checks_failed", "declined": "checks_declined", "retracted": "checks_declined"}


@dataclass(frozen=True)
class Ports:
    local: Callable[[datetime], datetime]                                 # UTC -> the wearer's local time
    paused: Callable[[datetime], bool]                                    # inside a vacation
    commitments: Callable[[date, date], list[dict]]                       # rows with status, report_timing for for_date in [start, end]
    evaluations: Callable[[date, date], list[dict]]                       # daily evaluation rows for local_date in [start, end]
    checks: Callable[[date, date], list[dict]] | None = None              # spot checks (status) for local_date in [start, end]; None: not running
    quiet: Callable[[datetime], bool] | None = None                       # D140: inside his quiet hours (downtime there is not reported)


@dataclass(frozen=True)
class WeekFacts:
    start: date
    end: date
    kept: int = 0
    partly: int = 0
    not_kept: int = 0
    unanswered: int = 0                                   # lapsed: the report window passed without an answer
    open: int = 0
    outside_time: int = 0                                 # Kept or Partly reported too late or too early, so it did not count
    unproven: int = 0                                     # Kept whose spot check was not passed
    checks: int | None = None
    checks_passed: int = 0
    checks_failed: int = 0
    checks_declined: int = 0                              # "I can't show it now" or "I didn't actually do it"
    checks_waiting: int = 0
    evaluated: int = 0
    vacation_days: int = 0
    check_ins_ok: int = 0
    check_ins_due: int = 0
    tokens: int = 0
    lines_assigned: int | None = None                     # work queue Q4 (owner, 2026-11-14): None when lines are not wired
    lines_done: int = 0
    lines_owed: int = 0
    recovery_verified: int | None = None                  # None when recovery tasks are not wired
    recovery_hours: float = 0.0
    health_uses: int | None = None                        # G2 (owner, 2026-11-15): None when not wired; counted, never judged here
    health_detail: str = ""
    partner_releases: int = 0                             # owner, 2026-11-29: releases with a partner (no limit, shown here)
    plans_days: tuple = ()                                # owner, 2026-11-29: days a task came off for "I have plans" (no limit, shown here)
    month: dict | None = None                             # B8 (owner, 2026-11-16): the first Sunday of a month, last month's numbers
    promises: tuple = ()                                  # B2 (owner, 2026-11-16): what he wrote he'd do better, the week before
    settings_changed: tuple = ()                          # G4 (owner, 2026-11-15): "quiet hours 22:00-07:00 -> 23:00-08:00", ...
    operator_actions: tuple = ()                          # owner, 2026-11-30: owner commands that changed something ("incident-withdraw (Sat 28 Nov)")
    downtime: tuple = ()                                  # owner, 2026-11-30: (minutes, deadlines moved) per stretch the bot was off
    downtime_awake: bool = False                          # D140: only the time outside his quiet hours is counted
    days: tuple = ()                                      # owner, 2026-11-17: (date, "clean" | "missed" | "vacation" | "none") per day, for the card
    training_weeks: tuple = ()                            # D115: {"start": date, "done", "excused", "missed"} per week, oldest first
    sleep_nights: tuple = ()                              # D115: {"night": date, "score": int | None, "hours": float | None} for the week's nights
    lifts: tuple = ()                                     # D115: {"name", "points": ((date, kg), ...)} for lifts logged on 2+ days

    @property
    def commitments(self) -> int:
        return self.kept + self.partly + self.not_kept + self.unanswered + self.open


def _grouped(actions) -> list[str]:
    """Inspection, 2026-12-07: "claude (Tue 1 Dec); claude (Tue 1 Dec); ..." twenty times became one entry per command, with its count and days."""
    groups: dict[str, tuple[int, list[str]]] = {}
    for item in actions:
        command, _, day = item.partition(" (")
        count, days = groups.get(command, (0, []))
        day = day.rstrip(")")
        groups[command] = (count + 1, days + [day] if day and day not in days else days)
    return [f"{command}{f' x{count}' if count > 1 else ''}" + (f" ({', '.join(days)})" if days else "") for command, (count, days) in groups.items()]


def _day(d: date) -> str:
    return f"{d.strftime('%a')} {d.day} {d.strftime('%b')}"


def _it(n: int) -> str:
    return "it" if n == 1 else "they"


MONTHLY_ASK = ("Once a month we look at the arrangement: keep everything as it is, make something stricter, or ask to loosen something? "
               "Tell me which and what.")   # B8 (owner, 2026-11-16): the answer is read by Claude; nothing changes by itself
WELLBEING_ASK = "And honestly: how are you, body and mind? Any answer is fine; it never counts against you."   # owner, 2026-11-16 (6d)


def week_card(f: WeekFacts) -> dict:
    """Owner, 2026-11-17: the week as a picture (visuals/cards.py). Only what the text says too; never the Trust score or the token pool."""
    tiles = []
    if f.check_ins_due:
        tiles.append({"label": "Check-ins", "done": f.check_ins_ok, "total": f.check_ins_due})
    if f.commitments:
        tiles.append({"label": "Commitments", "done": f.kept, "total": f.commitments})
    if f.checks:
        tiles.append({"label": "Spot checks", "done": f.checks_passed, "total": f.checks})
    if f.lines_assigned:
        tiles.append({"label": "Lines", "done": f.lines_done, "total": f.lines_assigned})
    tiles.append({"label": "Tokens", "value": str(f.tokens)})
    card = {"type": "week", "title": f"Your week, {_day(f.start)} to {_day(f.end)}",
            "days": [{"label": d.strftime("%a"), "state": s} for d, s in f.days], "tiles": tiles[:5]}
    if any(w["done"] or w["excused"] or w["missed"] for w in f.training_weeks):
        card["training"] = [{"label": f"{w['start'].day} {w['start']:%b}", "done": w["done"], "excused": w["excused"], "missed": w["missed"]}
                            for w in f.training_weeks]
    if any(n["score"] is not None or n["hours"] is not None for n in f.sleep_nights):
        card["sleep"] = [{"label": n["night"].strftime("%a"), "score": n["score"], "hours": n["hours"]} for n in f.sleep_nights]
    if f.lifts:
        card["lifts"] = [{"name": l["name"], "points": [[f"{d.day} {d:%b}", kg] for d, kg in l["points"]]} for l in f.lifts]
    return card


def training_kind(o: dict) -> str | None:
    """D115: "done", "excused" (moved: plans, an exemption, no free time, health), "missed", or None (an optional short session not done,
    or still open)."""
    status, outcome, key = o.get("status"), o.get("outcome"), str(o.get("catalog_key") or "")
    if status == "passed":
        return "done"
    if key.startswith("training:short:"):
        return None
    if status == "failed" or outcome == "missed":
        return "missed"
    return "excused" if status in ("cancelled", "skipped") else None


def _training_text(f: WeekFacts) -> str | None:
    if not any(x["done"] or x["excused"] or x["missed"] for x in f.training_weeks):
        return None                                       # no training at all (a wearer without a plan): nothing to say
    w = f.training_weeks[-1]
    if not (w["done"] or w["excused"] or w["missed"]):
        line = "Training: no session this week."
    else:
        line = f"Training: {w['done']} session{'s' if w['done'] != 1 else ''} done, {w['excused']} moved or excused, {w['missed']} missed."
    done = sum(x["done"] for x in f.training_weeks)
    return line + f" Over the last {len(f.training_weeks)} weeks: {done} done."


def _sleep_text(f: WeekFacts) -> str | None:
    scores = [n["score"] for n in f.sleep_nights if n["score"] is not None]
    if not scores:
        return None
    worst = min(f.sleep_nights, key=lambda n: 999 if n["score"] is None else n["score"])
    return (f"Sleep: score {round(sum(scores) / len(scores))} on average over {len(scores)} night{'s' if len(scores) != 1 else ''} "
            f"(best {max(scores)}, lowest {worst['score']} on {worst['night'].strftime('%a')}).")


def _lifts_text(f: WeekFacts) -> str | None:
    if not f.lifts:
        return None
    return "Top weights: " + "; ".join(f"{l['name'].replace('_', ' ')} {l['points'][0][1]:g} -> {l['points'][-1][1]:g} kg" for l in f.lifts) + "."


def render_week(f: WeekFacts) -> str:
    return _render_week(f) + "\n" + WELLBEING_ASK


def _render_week(f: WeekFacts) -> str:
    lines = [f"Your week, {_day(f.start)} to {_day(f.end)}."]
    if f.commitments:
        parts = [f"{f.kept} kept", f"{f.partly} partly", f"{f.not_kept} not kept"]
        if f.unanswered:
            parts.append(f"{f.unanswered} never answered")
        if f.open:
            parts.append(f"{f.open} still open")
        line = f"Commitments: {f.commitments} ({', '.join(parts)})."
        if f.outside_time:
            line += f" {f.outside_time} reported outside {'its' if f.outside_time == 1 else 'their'} time, so {_it(f.outside_time)} didn't count."
        if f.unproven:
            line += f" {f.unproven} kept but not shown in the spot check, so {_it(f.unproven)} didn't count."
        lines.append(line)
    else:
        lines.append("Commitments: none this week.")
    if f.checks is not None:
        if f.checks:
            parts = [f"{f.checks_passed} passed"]
            if f.checks_failed:
                parts.append(f"{f.checks_failed} not passed")
            if f.checks_declined:
                parts.append(f"{f.checks_declined} not shown")
            if f.checks_waiting:
                parts.append(f"{f.checks_waiting} still open")
            lines.append(f"Spot checks: {f.checks} ({', '.join(parts)}).")
        # Inspection, 2026-12-07: no "Spot checks: none" line (they are dormant by his choice, 2026-11-29); it was noise every week.
    if f.evaluated:
        days = f"{_day(f.start)} to {_day(f.end - timedelta(days=1))}"
        lines.append(f"Check-ins ({days}): {f.check_ins_ok} of {f.check_ins_due} answered.")
        tokens = f"Tokens earned ({days}): {f.tokens}."
        if f.vacation_days:
            # Owner, 2026-11-29: paused days are not only vacation (no lock worn, or "I have plans") — said as what they are.
            tokens += f" {f.vacation_days} paused day{'s' if f.vacation_days != 1 else ''} (no lock, vacation or plans)."
        lines.append(tokens)
    else:
        lines.append("Check-ins and tokens: no finished days to count yet.")
    if f.month is not None:
        m = f.month
        lines.append(f"Your month ({m['name']}): {m['tokens']} token{'s' if m['tokens'] != 1 else ''} earned, {m['check_ins_ok']} of "
                     f"{m['check_ins_due']} check-ins answered over {m['days']} counted days.")
        lines.append(MONTHLY_ASK)
    for promise in f.promises:
        lines.append(f"The week before, you wrote you'd do better: \"{promise[:200]}\" Did you? Tell me honestly.")
    if f.lines_assigned is not None:
        line = f"Lines: {f.lines_assigned} assigned, {f.lines_done} done."
        if f.lines_owed:
            line += f" {f.lines_owed} still owed."
        lines.append(line)
    if f.recovery_verified:
        lines.append(f"Recovery tasks verified: {f.recovery_verified} ({f.recovery_hours:g} hours off your Penalty Window).")
    if f.settings_changed:
        lines.append("Settings changed: " + "; ".join(f.settings_changed) + ".")
    if f.operator_actions:
        lines.append("Owner commands used: " + "; ".join(_grouped(f.operator_actions)) + ". Claude reviews them.")
    if f.downtime:
        total = sum(m for m, _moved in f.downtime)
        moved = sum(n for _m, n in f.downtime)
        longest = max(m for m, _moved in f.downtime)
        lines.append(f"The bot was off{' outside your quiet hours' if f.downtime_awake else ''} {len(f.downtime)} time{'s' if len(f.downtime) != 1 else ''}, {total // 60} h {total % 60} min in all "
                     f"(longest {longest // 60} h {longest % 60} min)" + (f"; {moved} deadline{'s' if moved != 1 else ''} moved for it." if moved else "."))
    if f.partner_releases:
        lines.append(f"Releases with your partner: {f.partner_releases}.")
    if f.plans_days:
        lines.append(f"Tasks off for your plans: {len(f.plans_days)} ({', '.join(_day(d) for d in f.plans_days)}). No consequence; just so you see it.")
    if f.health_uses:
        lines.append(f"Health uses: {f.health_uses} ({f.health_detail}). A health need never counts against you.")
    for extra in (_training_text(f), _lifts_text(f), _sleep_text(f)):
        if extra:
            lines.append(extra)
    lines.append(f"Today is counted after midnight. {OFF_HINT}")
    return "\n".join(lines)


class WeeklyReview:
    def _awake(self, row: dict) -> tuple[int, int] | None:
        """D140 (owner, 2026-12-07, "Outside quiet hours"): (minutes off outside his quiet hours, deadlines moved) of one stretch, or None when
        it was all in quiet hours and moved nothing (his PC sleeping overnight is not news). Counted in 5-minute steps."""
        minutes, moved = int(row["minutes"]), int(row["deadlines_moved"])
        if self._ports.quiet is None:
            return minutes, moved
        try:
            at, until = _parse_utc(row["down_since"]), _parse_utc(row["back_at"])
        except (KeyError, TypeError, ValueError):
            return minutes, moved
        awake, step = 0, timedelta(minutes=5)
        while at < until:
            if not self._ports.quiet(at):
                awake += min(5, int((until - at).total_seconds() // 60) or 1)
            at += step
        awake = min(awake, minutes)
        return (awake, moved) if awake or moved else None

    def __init__(self, core: CoreDatabase, *, user_id: str, ports: Ports) -> None:
        self._core = core
        self.user_id = user_id
        self._ports = ports
        self.lines_between: Callable[[date, date], list[dict]] | None = None       # Q4: lines.service.LineService.get_lines_between
        self.plans_between: Callable[[date, date], list[str]] | None = None        # owner, 2026-11-29: obedience.service.get_plans_days
        self.partner_between: Callable[[date, date], list[dict]] | None = None     # owner, 2026-11-29: exemptions.service.get_partner_releases
        self.lines_owed: Callable[[], int] | None = None
        self.promises_between: Callable[[date, date], list[str]] | None = None     # B2: lines.service.LineService.get_promises_between
        self.recovery_between: Callable[[date, date], list[dict]] | None = None    # Q4: recovery_tasks.service.RecoveryTasks.get_tasks_between
        self.health_between: Callable[[date, date], list[dict]] | None = None      # G2: system.health_pattern.health_uses over local dates
        self.settings_between: Callable[[date, date], list[dict]] | None = None    # G4: settings_watch changes over local dates
        self.operator_between: Callable[[date, date], list[dict]] | None = None    # owner, 2026-11-30: audit_log.get_operator_actions
        self.downtime_between: Callable[[date, date], list[dict]] | None = None    # owner, 2026-11-30: audit_log.get_downtime
        self.training_between: Callable[[date, date], dict[str, dict]] | None = None  # D115: obedience.service.get_training_outcomes
        self.sleep_between: Callable[[date, date], list[dict]] | None = None       # D115: health_data.service.get_sleep_nights
        self.lifts_between: Callable[[date, date], list[dict]] | None = None       # D115: training.service.get_top_weights

    # ------------------------------------------------------------------ the switch

    def is_on(self, user_id: str) -> bool:
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT enabled FROM weekly_review_settings WHERE user_id = ?", (user_id,))
        return row is None or bool(row["enabled"])

    def set(self, user_id: str, on: bool, *, now: datetime) -> bool:
        """True when the setting changed."""
        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT enabled FROM weekly_review_settings WHERE user_id = ?", (user_id,))
            if (row is None or bool(row["enabled"])) == on:
                return False
            tx.execute("INSERT INTO weekly_review_settings (user_id, enabled, updated_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(user_id) DO UPDATE SET enabled = excluded.enabled, updated_at = excluded.updated_at",
                       (user_id, 1 if on else 0, _iso(now)))
            write_event(tx, DomainEvent(event_type="weekly_review.turned_on" if on else "weekly_review.turned_off", source_module="weekly_review",
                                        occurred_at=now, payload={"user_id": user_id}))
            return True

        return apply_transition(self._core, write=write)

    # ------------------------------------------------------------------ the facts

    def facts(self, week_start: date) -> WeekFacts:
        end = week_start + timedelta(days=6)
        counts: dict[str, int] = {}

        def add(key: str) -> None:
            counts[key] = counts.get(key, 0) + 1

        for row in self._ports.commitments(week_start, end):
            status, timing = row.get("status"), row.get("report_timing")
            if status in _STATUS_KEYS:
                add(_STATUS_KEYS[status])
            if status in ("kept", "partly") and timing in ("late", "too_soon"):
                add("outside_time")
            if status == "kept" and timing == "unproven":
                add("unproven")
        if self._ports.checks is not None:
            rows = [r for r in self._ports.checks(week_start, end) if r.get("status") != "cancelled"]
            counts["checks"] = len(rows)
            for r in rows:
                add(_CHECK_KEYS.get(r.get("status"), "checks_waiting"))
        evaluations = self._ports.evaluations(week_start, end - timedelta(days=1))
        active = [r for r in evaluations if not r.get("paused")]
        counts["evaluated"] = len(evaluations)
        counts["vacation_days"] = len(evaluations) - len(active)
        counts["check_ins_ok"] = sum(int(r.get("check_ins_ok") or 0) for r in active)
        counts["check_ins_due"] = sum(int(r.get("check_ins_due") or 0) for r in active)
        counts["tokens"] = sum(int(r.get("tokens_earned") or 0) for r in evaluations)
        by_day = {str(r.get("local_date")): r for r in evaluations}

        def state(d: date) -> str:
            row = by_day.get(d.isoformat())
            if row is None:
                return "none"
            return "vacation" if row.get("paused") else ("clean" if row.get("clean") else "missed")

        counts["days"] = tuple((week_start + timedelta(days=i), state(week_start + timedelta(days=i))) for i in range(7))
        if self.lines_between is not None:
            rows = self.lines_between(week_start, end)
            counts["lines_assigned"] = sum(int(r.get("required") or 0) for r in rows)
            counts["lines_done"] = sum(int(r.get("done") or 0) for r in rows)
            counts["lines_owed"] = int(self.lines_owed()) if self.lines_owed is not None else 0
        if week_start.day <= 7 or (end - timedelta(days=1)).day <= 7:
            counts["month"] = self._month(end - timedelta(days=1))
        if self.promises_between is not None:
            counts["promises"] = tuple(self.promises_between(week_start - timedelta(days=7), week_start))
        if self.recovery_between is not None:
            passed = [r for r in self.recovery_between(week_start, end) if r.get("status") == "passed"]
            counts["recovery_verified"] = len(passed)
            counts["recovery_hours"] = float(len(passed) * RECOVERY_HOURS)
        if self.partner_between is not None:
            counts["partner_releases"] = len(self.partner_between(week_start, end))
        if self.plans_between is not None:
            counts["plans_days"] = tuple(date.fromisoformat(d) for d in self.plans_between(week_start, end))
        if self.health_between is not None:
            from system.health_pattern import describe
            uses = self.health_between(week_start, end)
            counts["health_uses"], counts["health_detail"] = len(uses), describe(uses)
        if self.operator_between is not None:
            counts["operator_actions"] = tuple(f"{r['command']} ({_day(date.fromisoformat(r['created_at'][:10]))})" for r in self.operator_between(week_start, end))
        if self.downtime_between is not None:
            counts["downtime"] = tuple(d for d in (self._awake(r) for r in self.downtime_between(week_start, end)) if d is not None)
            counts["downtime_awake"] = self._ports.quiet is not None
        if self.settings_between is not None:
            from settings_watch.service import LABELS
            counts["settings_changed"] = tuple(f"{LABELS.get(c['key'], c['key'])} {c['old']} -> {c['new']}" for c in self.settings_between(week_start, end))
        if self.training_between is not None:
            first = week_start - timedelta(days=7 * (TRAINING_WEEKS - 1))
            outcomes = self.training_between(first, end)
            weeks = []
            for i in range(TRAINING_WEEKS):
                start = first + timedelta(days=7 * i)
                tally = {"start": start, "done": 0, "excused": 0, "missed": 0}
                for day, o in outcomes.items():
                    kind = training_kind(o) if start.isoformat() <= day <= (start + timedelta(days=6)).isoformat() else None
                    if kind is not None:
                        tally[kind] += 1
                weeks.append(tally)
            counts["training_weeks"] = tuple(weeks)
            if self.lifts_between is not None:
                by_lift: dict[str, dict] = {}
                for r in self.lifts_between(first, end):
                    by_lift.setdefault(r["exercise"], {})[r["date"]] = float(r["weight"])
                shown = sorted((n for n, pts in by_lift.items() if len(pts) >= 2),
                               key=lambda n: (MAIN_LIFTS.index(n) if n in MAIN_LIFTS else len(MAIN_LIFTS), n))[:3]
                counts["lifts"] = tuple({"name": n, "points": tuple((date.fromisoformat(d), kg) for d, kg in sorted(by_lift[n].items()))}
                                        for n in shown)
        if self.sleep_between is not None:
            nights = {str(r["night_date"]): r for r in self.sleep_between(week_start, end)}
            counts["sleep_nights"] = tuple({"night": week_start + timedelta(days=i),
                                            "score": nights.get((week_start + timedelta(days=i)).isoformat(), {}).get("score"),
                                            "hours": nights.get((week_start + timedelta(days=i)).isoformat(), {}).get("asleep_hours")}
                                           for i in range(7))
        return WeekFacts(start=week_start, end=end, **counts)

    def _month(self, sunday: date) -> dict | None:
        """B8: on the first Sunday of a month, the previous month's numbers from the daily evaluations."""
        if sunday.day > 7:
            return None
        first = sunday.replace(day=1)
        start = (first - timedelta(days=1)).replace(day=1)
        rows = [r for r in self._ports.evaluations(start, first - timedelta(days=1)) if not r.get("paused")]
        return {"name": start.strftime("%B"), "days": len(rows), "tokens": sum(int(r.get("tokens_earned") or 0) for r in rows),
                "check_ins_ok": sum(int(r.get("check_ins_ok") or 0) for r in rows),
                "check_ins_due": sum(int(r.get("check_ins_due") or 0) for r in rows)}

    # ------------------------------------------------------------------ Sunday evening

    def run(self, now: datetime) -> str | None:
        """Decides this week's review when it is due: 'sent', 'vacation', or None (not due, off, or already decided)."""
        local = self._ports.local(now)
        if local.weekday() != 6 or local.time() < SEND_AT or not self.is_on(self.user_id):
            return None
        week_start = local.date() - timedelta(days=6)
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM weekly_reviews WHERE user_id = ? AND week_start = ?", (self.user_id, week_start.isoformat())):
                return None
        outcome = "vacation" if self._ports.paused(now) else "sent"
        facts = self.facts(week_start) if outcome == "sent" else None
        text = render_week(facts) if facts is not None else None
        # Owner, 2026-11-17: the week as a picture too; the text stays the whole message.
        embed = EmbedSpec(title="\U0001F4C5 Your week", description=text, color="blue", card=week_card(facts)) if text and len(text) <= 4000 else None

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("INSERT OR IGNORE INTO weekly_reviews (user_id, week_start, decided_at, outcome) VALUES (?, ?, ?, ?)",
                              (self.user_id, week_start.isoformat(), _iso(now), outcome)).rowcount
            if not done:
                return False
            if text is not None:
                enqueue_in_transaction(tx, user_id=self.user_id, kind="weekly_review", dedupe_key=f"weekly_review:{week_start.isoformat()}",
                                       text=text, now=now, embed=embed)
            write_event(tx, DomainEvent(event_type="weekly_review.week_decided", source_module="weekly_review", occurred_at=now,
                                        payload={"user_id": self.user_id, "week_start": week_start.isoformat(), "outcome": outcome}))
            return True

        if not apply_transition(self._core, write=write):
            return None
        logger.info("Weekly review for the week of %s: %s.", week_start.isoformat(), outcome)
        return outcome

    async def loop(self, clock, interval_seconds: float = 300.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.run, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("The weekly review failed; will retry.")
            await asyncio.sleep(interval_seconds)


def _parse_utc(value: str) -> datetime:
    from infrastructure.time_format import parse_iso
    return parse_iso(value)
