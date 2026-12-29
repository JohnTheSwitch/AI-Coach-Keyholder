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

# D224: the kinds Claude may raise a finding of, with their Trust domain (routine or honesty).
_RAISABLE = {"obedience_missed": "routine", "checkin_noncompliance": "routine", "contradiction": "honesty"}


def _day(value: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise CommandRefused(f"not a date (YYYY-MM-DD): {value!r}") from exc


def build_claude_ops(core, *, owner_user_id: str, obedience=None, signals=None, trust_manager=None, penalty_engine=None,
                     honesty_domain: str = "honesty", exemptions=None, lines=None, health=None, routine_domain: str = "routine",
                     tokens: bool = False, check_ins=None, health_break=None) -> ClaudeOps:
    handlers = {}

    def refuse_on_break(now: datetime) -> None:
        if health_break is not None and health_break.is_on(now):
            raise CommandRefused("he is on a health break: no tasks, workouts or photo check-ins until he says it is better")

    if health_break is not None:
        def health_break_start(args, reason, now):
            bid = health_break.start(str(args["what"]), reason=reason, now=now)
            if bid is None:
                raise CommandRefused("a health break already runs")
            return f"health break {bid} started"

        def health_break_end(args, reason, now):
            refused = not health_break.is_on(now)
            said = health_break.end(now)
            if refused:
                raise CommandRefused(said)
            return "health break ended"
        handlers["health-break-start"], handlers["health-break-end"] = health_break_start, health_break_end

    if check_ins is not None:
        def photo_check(args, reason, now):
            refuse_on_break(now)
            row_id = check_ins.order_photo_by_claude(now, reason=reason)
            if row_id is None:
                raise CommandRefused("photo check-ins are off, or one was already ordered today")
            return f"photo check-in {row_id} ordered"
        handlers["photo-check"] = photo_check

    if tokens:
        def token_adjust(args, reason, now):
            from release_engine.service import adjust_tokens_by_claude
            delta = {"+1": 1, "1": 1, "-1": -1}.get(str(args["delta"]).strip())
            if delta is None:
                raise CommandRefused("delta must be +1 or -1")
            adjust_tokens_by_claude(core, user_id=owner_user_id, delta=delta, reason=reason, now=now)
            return f"token balance {'+1' if delta > 0 else '-1'}"
        handlers["token-adjust"] = token_adjust

        def workout_credit(args, reason, now):
            from release_engine.token_workouts import NAMES, credit_by_claude
            kind = str(args["kind"]).strip().lower()
            if kind not in NAMES:
                raise CommandRefused("kind must be upper or legs")
            on = _day(args["date"])
            today = now.astimezone().date()                    # the clock of his own PC
            if not 0 <= (today - on).days <= 14:
                raise CommandRefused("the workout must be from the last 14 days")
            if not credit_by_claude(core, user_id=owner_user_id, kind=kind, day=on, reason=reason, now=now):
                raise CommandRefused("that half of the pair is already done for the next token")
            return f"{NAMES[kind]} on {on} counts toward the next token's pair"
        handlers["workout-credit"] = workout_credit

        def token_price_reset(args, reason, now):
            from release_engine.conditioning import reset_and_stop
            reset_and_stop(core, user_id=owner_user_id, reason=reason, now=now)
            return "Progressive Conditioning is back at its start and off"
        handlers["token-price-reset"] = token_price_reset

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

        def lines_next(args, reason, now):
            why = lines.put_next(str(args["assignment_id"]), now)
            if why is not None:
                raise CommandRefused(why)
            return f"lines {args['assignment_id']} are in Chaster now"
        handlers["lines-next"] = lines_next

    if exemptions is not None:
        def exemption_shorten(args, reason, now):
            try:
                until = datetime.fromisoformat(str(args["until"]).strip())
            except ValueError as exc:
                raise CommandRefused(f"not a time: {exc}") from exc
            if until.tzinfo is None:
                raise CommandRefused("until needs its UTC offset")
            end = exemptions.shorten_by_claude(str(args["exemption_id"]), until, reason=reason, now=now)
            if end is None:
                raise CommandRefused("not a running non-health exemption, or until is under 30 minutes away or not before its end")
            return f"exemption {args['exemption_id']} now ends {end}"
        handlers["exemption-shorten"] = exemption_shorten

        def exemption_extend(args, reason, now):
            try:
                until = datetime.fromisoformat(str(args["until"]).strip())
            except ValueError as exc:
                raise CommandRefused(f"not a time: {exc}") from exc
            if until.tzinfo is None:
                raise CommandRefused("until needs its UTC offset")
            end = exemptions.extend_by_claude(str(args["exemption_id"]), until, reason=reason, now=now)
            if end is None:
                raise CommandRefused("not a running wear exemption, or until is not later than its end or over 3 days past it")
            return f"exemption {args['exemption_id']} now ends {end}"
        handlers["exemption-extend"] = exemption_extend

        def exemption_void(args, reason, now):
            if not exemptions.void_decline(str(args["exemption_id"]), reason=reason, now=now):
                raise CommandRefused("no judge's decline with that id")
            return f"decline {args['exemption_id']} voided"
        handlers["exemption-void"] = exemption_void

    def note(args: dict, reason: str, now: datetime) -> str:
        from infrastructure.database import apply_transition
        from notifications.queue import enqueue_in_transaction
        text = str(args["text"]).strip()
        sent = apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=owner_user_id, kind="claude_coach",
                                                                                  dedupe_key=f"claude:cmd:{now.isoformat()}:{hash(text)}", text=text, now=now))
        return "queued" if sent else "not sent: he is unlocked and wants to be left alone (D310)"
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

        def task_assign(args, reason, now):
            refuse_on_break(now)
            day = _day(args["date"])
            try:
                at = datetime.fromisoformat(str(args["at"]).strip())
            except ValueError as exc:
                raise CommandRefused(f"not a time: {exc}") from exc
            if at.tzinfo is None:
                raise CommandRefused("at needs its UTC offset")
            row_id = obedience.plan_claude_task(day, str(args["text"]), at, reason=reason, now=now)
            if row_id is None:
                raise CommandRefused("empty text, a task-free day, or Claude already set a task that day")
            return f"task {row_id} set for {day.isoformat()}"
        handlers["task-assign"] = task_assign

        def task_busy(args, reason, now):
            said = obedience.swap_to_busy_by_claude(str(args["task_id"]), reason=reason, now=now)
            if said is None:
                raise CommandRefused("not a full-version task that is out with no photo, or no wear task fits his gear")
            return f"task {args['task_id']} {said}"
        handlers["task-busy"] = task_busy
        training = getattr(obedience, "training", None)
        if training is not None:
            def training_makeup(args, reason, now):
                refuse_on_break(now)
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
                refuse_on_break(now)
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

        def finding_raise(args, reason, now):
            import uuid

            from infractions.signals import SignalKind
            kind, detail, facts = str(args["kind"]).strip(), " ".join(str(args["detail"]).split()), " ".join(str(args["facts"]).split())
            if kind not in _RAISABLE or not detail or not facts:
                raise CommandRefused(f"kind must be one of {', '.join(_RAISABLE)}, with a detail and the facts")
            domain = honesty_domain if _RAISABLE[kind] == "honesty" else routine_domain
            raised = signals.raise_signal(user_id=owner_user_id, kind=SignalKind(kind), subject_id=f"claude:raise:{uuid.uuid4()}",
                                          trust_domain=domain, now=now, detail=detail, facts=f"Raised by Claude: {facts}",
                                          wearer_text=f"Claude noticed something: {detail}")
            if not raised:
                raise CommandRefused("not raised")
            return f"finding raised ({kind})"
        handlers["finding-raise"] = finding_raise

        def caged_offer(args, reason, now):
            """D196: the card for an earlier message, as a notification, with a fixed cost. Never twice for the same message."""
            from infractions.signals import EXEMPTION_ORGASM_DETAIL, SignalKind, past_caged_question, self_report_buttons
            from infrastructure.database import apply_transition
            from infrastructure.time_format import iso
            from notifications.queue import enqueue_in_transaction
            try:
                said = datetime.fromisoformat(str(args["said_at"]).strip())
            except ValueError as exc:
                raise CommandRefused(f"not a time: {exc}") from exc
            statement, during, tokens = str(args["statement"]).strip(), str(args["during"]).strip(), str(args["tokens"]).strip()
            if said.tzinfo is None or said > now or not statement or during not in ("locked", "exemption") or tokens not in ("1", "2"):
                raise CommandRefused("needs a past said_at with its UTC offset, the statement, during locked|exemption and tokens 1|2")
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM infraction_signals WHERE user_id = ? AND kind = ? AND explanation_at = ?",
                                (owner_user_id, SignalKind.CAGED_ORGASM.value, iso(said))):
                    raise CommandRefused("that message already has its card")
            signal_id = signals.offer_self_report(user_id=owner_user_id, statement=statement, trust_domain=routine_domain, now=now,
                                                  kind=SignalKind.CAGED_ORGASM, said_at=said, token_cost=int(tokens),
                                                  detail=EXEMPTION_ORGASM_DETAIL if during == "exemption" else None)
            if not signal_id:
                raise CommandRefused("not offered")
            text = past_caged_question(said.strftime("%a %d %b at %H:%M").replace(" 0", " "), statement, exemption=during == "exemption", tokens=int(tokens))
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(
                tx, user_id=owner_user_id, kind="infraction", dedupe_key=f"caged:offer:{signal_id}", now=now, immediate=True,
                text=text, actions=self_report_buttons(signal_id)))
            return f"card {signal_id} offered ({tokens} token(s))"
        handlers["caged-offer"] = caged_offer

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
