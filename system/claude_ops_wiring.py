"""
system/claude_ops_wiring.py

Owner, 2026-12-01 ("something like an api"): the handlers behind Claude's commands (claude_ops/service.py), each one module's own public
method. Built in the composition root from whatever services this bot has; a command whose service is missing is refused.
"""

from __future__ import annotations

from datetime import date, datetime

from claude_ops.service import ClaudeOps, CommandRefused

__all__ = ["build_claude_ops"]

# Owner, 2026-12-03 (the "cleared a consequence" DM after a sleep score): commands that grant rather than clear say what they did.
_REVIEW_LEADS = {"sleep-score-record": "Claude entered a sleep score from your screenshot",
                 "training-credit": "Claude counted a training session from your workout app's screenshot",
                 "training-today": "Claude made today's workout your task in place of the day's task"}


def _day(value: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise CommandRefused(f"not a date (YYYY-MM-DD): {value!r}") from exc


def build_claude_ops(core, *, owner_user_id: str, obedience=None, signals=None, trust_manager=None, penalty_engine=None,
                     honesty_domain: str = "honesty", exemptions=None, lines=None, health=None) -> ClaudeOps:
    handlers = {}

    if health is not None:
        def sleep_score_record(args, reason, now):
            from datetime import timezone
            night = _day(args["night_date"])
            try:
                score = int(str(args["score"]).strip())
                hours = None if str(args["asleep_hours"]).strip() in ("", "-") else float(str(args["asleep_hours"]).strip())
                raw = str(args["sleep_start"]).strip()
                start = None if raw in ("", "-") else datetime.fromisoformat(raw)
            except ValueError as exc:
                raise CommandRefused(f"not understood: {exc}") from exc
            if start is not None and start.tzinfo is None:
                raise CommandRefused("sleep_start needs its UTC offset, e.g. +01:00")
            try:
                health.record_apple_score(night, score, asleep_hours=hours,
                                          sleep_start=None if start is None else start.astimezone(timezone.utc), now=now)
            except ValueError as exc:
                raise CommandRefused(str(exc)) from exc
            return f"sleep score {score} recorded for the night ending {night.isoformat()}"
        handlers["sleep-score-record"] = sleep_score_record

    if lines is not None:
        def lines_drop_withdrawn(args, reason, now):
            if not lines.drop_withdrawn(str(args["assignment_id"]), now=now):
                raise CommandRefused("no open lines with that id whose incident was withdrawn")
            return f"lines {args['assignment_id']} dropped"
        handlers["lines-drop-withdrawn"] = lines_drop_withdrawn

    if exemptions is not None:
        def exemption_void(args, reason, now):
            if not exemptions.void_decline(str(args["exemption_id"]), reason=reason, now=now):
                raise CommandRefused("no judge's decline with that id")
            return f"decline {args['exemption_id']} voided"
        handlers["exemption-void"] = exemption_void

    def note(args: dict, reason: str, now: datetime) -> str:
        from infrastructure.database import apply_transition
        from notifications.queue import enqueue_in_transaction
        text = str(args["text"]).strip()
        apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=owner_user_id, kind="claude_coach",
                                                                           dedupe_key=f"claude:cmd:{now.isoformat()}:{hash(text)}", text=text, now=now))
        return "queued"
    handlers["note"] = note

    if obedience is not None:
        def task_excuse(args, reason, now):
            if args["outcome"] not in obedience.EXCUSES:
                raise CommandRefused(f"outcome must be one of {', '.join(obedience.EXCUSES)}")
            if not obedience.excuse(str(args["task_id"]), args["outcome"], reason=reason, now=now):
                raise CommandRefused("no open task with that id")
            return f"task {args['task_id']} cancelled ({args['outcome']})"

        def task_to_plans(args, reason, now):
            day = _day(args["date"]).isoformat()
            if not obedience.correct_to_plans(day, reason=reason, now=now):
                raise CommandRefused("no task failed as missed on that day")
            return f"{day}: the missed task is now 'I have plans'"
        handlers["task-excuse"], handlers["task-to-plans"] = task_excuse, task_to_plans
        training = getattr(obedience, "training", None)
        if training is not None:
            def training_makeup(args, reason, now):
                origin = _day(args["origin"]).isoformat()
                if not training.set_makeup(_day(args["date"]), str(args["session"]), origin, reason=reason, now=now):
                    raise CommandRefused("not set: a full session only, on a day without one of its own and not a busy day")
                return f"make-up of {origin} on {args['date']} ({args['session']})"

            def training_correct(args, reason, now):
                if not training.correct_session(_day(args["date"]), str(args["session"]), reason=reason, now=now):
                    raise CommandRefused("not changed: only a leg day to the other leg session")
                return f"{args['date']} recorded as {args['session']}"
            handlers["training-makeup"], handlers["training-correct"] = training_makeup, training_correct

            def training_log(args, reason, now):
                try:
                    at = datetime.fromisoformat(str(args["at"]).strip())
                except ValueError as exc:
                    raise CommandRefused(f"not a time: {exc}") from exc
                if at.tzinfo is None:
                    raise CommandRefused("at needs its UTC offset, e.g. 2026-11-22T13:50+01:00")
                done = training.log_past(at, str(args["line"]), reason=reason, now=now)
                if done is None:
                    raise CommandRefused("not filed: an exercise of the plan with a weight (none for body weight) and reps, at a past time")
                return done
            handlers["training-log"] = training_log

            def training_today(args, reason, now):
                origin = _day(args["origin"]).isoformat()
                row = obedience.today_row(now)
                if not obedience.can_take_training(row, unanswered_ask=True):
                    raise CommandRefused("today's task is already answered, out in Chaster or decided (or there is none)")
                day = date.fromisoformat(row["local_date"])
                if not training.set_makeup(day, str(args["session"]), origin, reason=reason, now=now, busy_ok=True):
                    raise CommandRefused("not set: a full session only, on a day without one of its own")
                if not obedience.take_training_today(now, unanswered_ask=True):
                    raise CommandRefused("the make-up is set but today's task did not change (workouts switched off?)")
                return f"{day.isoformat()}: today's task is the make-up of {origin} ({args['session']})"
            handlers["training-today"] = training_today

        def training_credit(args, reason, now):
            from obedience.service import CLAUDE_CREDITABLE, credit_training
            day = _day(args["date"]).isoformat()
            if not credit_training(core, obedience.user_id, day, now, creditable=CLAUDE_CREDITABLE, by="claude_credit", reason=reason):
                raise CommandRefused("no training session that day was skipped for no free time or cancelled for plans or an exemption")
            return f"{day}: the training session counts as done"
        handlers["training-credit"] = training_credit

    if signals is not None:
        def finding_clear(args, reason, now):
            if not signals.clear_by_claude(str(args["signal_id"]), reason=reason, now=now):
                raise CommandRefused("no open finding with that id")
            return f"finding {args['signal_id']} cleared"

        def finding_count(args, reason, now):
            if not signals.count_by_claude(str(args["signal_id"]), reason=reason, now=now):
                raise CommandRefused("no undecided finding with that id")
            return f"finding {args['signal_id']} counts"
        handlers["finding-clear"], handlers["finding-count"] = finding_clear, finding_count

    if trust_manager is not None:
        def incident_withdraw(args, reason, now):
            if not trust_manager.withdraw_incident(str(args["incident_id"]), reason=reason, now=now):
                raise CommandRefused("no confirmed incident with that id")
            return f"incident {args['incident_id']} withdrawn"
        handlers["incident-withdraw"] = incident_withdraw

    if penalty_engine is not None:
        def penalty_window_end(args, reason, now):
            window_id = penalty_engine.terminate(reason=reason, now=now)
            if window_id is None:
                raise CommandRefused("no Penalty Window is running")
            return f"Penalty Window {window_id} ended"
        handlers["penalty-window-end"] = penalty_window_end

    review = None
    if signals is not None:
        def review(command: str, detail: str, now: datetime) -> None:
            import uuid

            from infractions.signals import SignalKind
            signals.raise_signal(user_id=owner_user_id, kind=SignalKind.TAMPERING, subject_id=f"claude:{command}:{uuid.uuid4()}",
                                 trust_domain=honesty_domain, now=now, detail=f"{_REVIEW_LEADS.get(command, 'A Claude command cleared a consequence')}: {detail}",
                                 wearer_text="", facts=f"claude_ops `{command}`: {detail}")

    return ClaudeOps(core, handlers=handlers, review=review)
