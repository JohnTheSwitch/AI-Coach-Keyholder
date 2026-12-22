"""
system/obedience_wiring.py

Wires the daily obedience tasks (owner, 2026-11-14; work queue Q4b) for the owner's own database: the spot checks' Chaster tasks port and lock
(one lock, one task slot; a spot check goes first), the wearer's free time and local date, and the infractions path for a missed or rejected
task (OBEDIENCE_TASK_MISSED, warning only). None, with a note, when the spot checks or the detector questions are not active.
"""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from infractions.signals import SignalKind
from obedience.service import ObedienceTasks, Ports
from schedule_windows.windows import WindowKind, classify

logger = logging.getLogger("ai_coach_keyholder.obedience")

__all__ = ["build_obedience", "build_task_board"]

_REASONS = {"missed": "no photo arrived by the deadline", "late": "the photo came after the deadline",
            "rejected": "the community rejected the photo", "abandoned": "it was given up in Chaster", "unanswered": "\"Are you alone right now?\" was never answered that day"}
_NO_PHOTO = {"missed": "it wasn't marked as done by the deadline", "late": "it was marked as done after the deadline"}      # D162: no photo was asked


def _named(row) -> str:
    """D210 (live, 2026-12-15: 'Yesterday's task ("") failed'): a task never chosen (its alone question unanswered) has no name to quote."""
    name = str(row.get("text") or "").strip()[:100]
    return f" (\"{name}\")" if name else ""


def build_task_board(core, obedience: ObedienceTasks, window_cfg, *, generic: bool = False, enabled=lambda: True):
    """P1, the task board (owner, 2026-11-15), on top of the obedience tasks: the same wearer, free time, gear, Chaster path and miss path."""
    from datetime import time, timedelta
    from obedience.service import ALONE, effective, get_obedience_state, plan_board_task
    from obedience.service import CUSTOM_FALLBACK
    from task_board.service import BOARD, EROTIC_DAYS, GENERIC_BOARD, BoardTask, TaskBoard, erotic_reward
    p = obedience._ports

    def day_end(d):
        """The last free-time moment of local day `d` (a board deadline)."""
        start, at = window_cfg.to_utc(d, time(0, 0)), window_cfg.to_utc(d, time(23, 45))
        while at > start and not p.free_time(at):
            at -= timedelta(minutes=15)
        return at

    def erotic_pick(day):
        """One task from the obedience catalogue, the full (alone) version; never one whose instructions live only in the DM (the gag)."""
        for _ in range(8):
            task = obedience._pick(day, ALONE)
            if task.kind == "erotic" and not task.dm_note and task.key != CUSTOM_FALLBACK.key:
                return BoardTask(f"e:{task.key}", task.text, erotic_reward(task.key, task.needs), EROTIC_DAYS, "erotic", task.needs)
        return None

    training = getattr(obedience, "training", None)
    return TaskBoard(core, user_id=obedience.user_id, erotic_pick=erotic_pick,
                     training_today=(lambda now: training.is_training_day_now(now)) if training is not None else (lambda now: False), owned=lambda: effective(obedience.owned_gear()), free_time=p.free_time, today=p.today,
                     day_end=day_end, local_clock=p.local_clock, paused=p.paused,
                     start_task=lambda row, now: plan_board_task(core, obedience.user_id, p.today(now), row["task_key"], row["text"], now),
                     task_state=lambda ident: get_obedience_state(core, ident),
                     raise_missed=lambda row, now: p.raise_failure(row, "missed", now), pool=GENERIC_BOARD if generic else BOARD, enabled=enabled)


def build_obedience(config, core, *, proof_checks, signals, window_cfg, notes: list, exemptions=None, features=None,
                    training_plan=None, alone=None) -> ObedienceTasks | None:
    """`training_plan`: another wearer's approved plan (a callable, owner 2026-11-17); None means the owner's own plan. `alone`: the hours another
    wearer is alone (schedule_settings.alone.AloneHours, D161): on such a day the daily task comes only then, and those hours count as free time
    for a task or a workout even during the work day (never in quiet hours)."""
    if proof_checks is None or signals is None:
        notes.append("Daily obedience tasks are NOT active: they need the spot checks' Chaster task setup and the detector questions.")
        return None
    p = proof_checks.ports
    user_id = proof_checks.user_id
    domain = getattr(config, "check_in_trust_domain", None) or "routine"

    def free_time(at: datetime) -> bool:
        kind = classify(window_cfg, at)
        return kind is WindowKind.DISCRETIONARY or (alone is not None and kind is not WindowKind.QUIET and alone.covers(window_cfg.local(at)))

    def task_time(at: datetime) -> bool:
        if not alone.settled(window_cfg.local(at).date()):
            return classify(window_cfg, at) is WindowKind.DISCRETIONARY
        return classify(window_cfg, at) is not WindowKind.QUIET and alone.covers(window_cfg.local(at))

    def door_time():
        """D271: when a closed-door task may be offered: inside their own check-in hours (the bot runs then), without them in free time."""
        from supervision.check_in_window import get_check_in_window
        own = get_check_in_window(core, user_id)

        def fits(at: datetime) -> bool:
            kind = classify(window_cfg, at)
            if own is None:
                return kind is WindowKind.DISCRETIONARY
            return kind is not WindowKind.QUIET and own[0] <= window_cfg.local(at).time().replace(tzinfo=None) <= own[1]
        return fits

    def alone_until(at: datetime) -> datetime | None:
        local = window_cfg.local(at)
        if not alone.covers(local):
            return None
        return at + (datetime.combine(local.date(), alone.get(local.date())[1]) - local.replace(tzinfo=None))

    def task_needs(task_id: str):
        """D195: how long a missed task takes (a full workout two hours), for whether an exemption excused it."""
        from obedience.naming import time_needed
        with core.transaction() as tx:
            row = tx.fetch_one("SELECT catalog_key FROM obedience_tasks WHERE id = ?", (task_id,))
        return time_needed(dict(row) if row is not None else None)

    signals.task_needs = task_needs

    def raise_failure(row: dict, reason: str, now: datetime) -> None:
        why = _REASONS.get(reason, reason)
        if reason in _NO_PHOTO and not proof_checks.photos():
            why = _NO_PHOTO[reason]
        what = _whose_day(row, window_cfg.local(now).date()) + (" workout" if str(row.get("catalog_key") or "").startswith("training:") else " task")
        signals.raise_signal(user_id=user_id, kind=SignalKind.OBEDIENCE_MISSED, subject_id=row["id"], trust_domain=domain, now=now,
                             detail=f"{what}{_named(row)} failed: {why}. It is decided: nothing can be sent for it now.",
                             wearer_text=f"{what} failed: {why}. What happened?",
                             facts=f"Task: {row['text']} Assigned; {reason}.",
                             window=_span(row, reason, now))

    from training.service import TrainingPlan
    plan = (TrainingPlan(core, user_id=user_id, free_time=free_time, today=p.today) if training_plan is None else
            TrainingPlan(core, user_id=user_id, free_time=free_time, today=p.today, plan=training_plan))
    tasks = ObedienceTasks(core, user_id=user_id, chaster=proof_checks.chaster,
                           ports=Ports(lock_id=p.lock_id, halted=p.halted, paused=p.paused, free_time=free_time, today=p.today,
                                       task_time=None if alone is None else task_time,
                                       door_time=None if alone is None else door_time,
                                       workout_time=None if training_plan is None else (lambda at: classify(window_cfg, at) is not WindowKind.QUIET),
                                       alone_until=(lambda at: None) if alone is None else alone_until,
                                       only_alone=lambda at: alone is not None and alone.settled(window_cfg.local(at).date()),
                                       local_clock=p.local_clock, slot_taken=lambda: proof_checks.get_open_check() is not None,
                                       raise_failure=raise_failure,
                                       in_exemption=(lambda: False) if exemptions is None else (lambda: exemptions.wear_exemption_in_force(user_id)),
                                       training=plan.day_task, training_tick=plan.tick,
                                       feature_on=(lambda f: True) if features is None else (lambda f: features.is_on(user_id, f)),
                                       midnight=lambda d: window_cfg.to_utc(d + timedelta(days=1), time(0, 0)),
                                       window_started=_window_started(core)))
    tasks.photos = lambda: proof_checks.photos()              # D162: one switch for tasks, spot checks and lines
    tasks.training = plan                                     # work queue Q4c: the bot wires its `log` and its Monday buttons
    # D136/D137 (owner, 2026-12-06: no daily task on Tuesdays, an optional one Monday and Thursday), per wearer since D151: `schedule no task`
    # and `schedule optional` in THIS database (his values are seeded on his install; another wearer starts with none).
    from schedule_settings.service import week_days_for
    tasks.task_free_weekdays = week_days_for(core.db_path, "no_task")
    tasks.optional_weekdays = week_days_for(core.db_path, "optional")
    from obedience.service import get_verified_training
    plan.done_on = lambda d, u=user_id: bool(get_verified_training(core, u, d))   # live, 2026-11-28: only leg days he did count
    from obedience.service import get_training_outcomes
    plan.outcome_on = lambda d, u=user_id: get_training_outcomes(core, u, d, d).get(d)   # owner, 2026-11-30: excused sessions are made up
    tasks.trust_domain = domain                               # owner, 2026-11-17: a task verified in Chaster earns like an answered check-in
    plan.after_today = tasks.take_training_today              # bug fix 2026-11-16: "Today" switches a task that is only planned
    plan.today_open = tasks.today_open                        # `extra training` only while today's task is not out yet
    notes.append("Daily obedience tasks are active: one a day at a random moment in free time, shown in Chaster.")
    return tasks


def _span(row: dict, reason: str, now: datetime) -> tuple[datetime, datetime]:
    """The time that is judged: from the day's plan to now, but for one that was simply not done only to its deadline. D174: found a day later, with the PC off in
    between, an opening that began after the deadline covered the whole span and excused it."""
    start = datetime.fromisoformat(row["created_at"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(row["deadline"].replace("Z", "+00:00")) if reason == "missed" and row.get("deadline") else now
    return start, max(start, min(end, now))


def _whose_day(row: dict, today) -> str:
    """D174: "Today's", "Yesterday's" or "Friday's": after a night or a day with the PC off the question comes later."""
    try:
        day = datetime.fromisoformat(row["local_date"]).date()
    except (KeyError, TypeError, ValueError):
        return "Today's"
    ago = (today - day).days
    return "Today's" if ago <= 0 else "Yesterday's" if ago == 1 else f"{day:%A}'s"


def _window_started(core):
    """Owner, 2026-12-02: when the running (or paused) Penalty Window started, or None; a read failure never holds a task back."""
    from system.penalty_policy import make_penalty_engine
    penalties = make_penalty_engine(core)

    def started():
        try:
            window = penalties.get_active_or_frozen_penalty_window()
        except Exception:
            logger.exception("The Penalty Window could not be read; the extra task is not held.")
            return None
        return None if window is None else window.created_at
    return started
