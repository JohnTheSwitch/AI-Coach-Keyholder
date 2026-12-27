"""Work queue Q4c (owner, 2026-11-15): his training plan in the bot: the schedule, A/B alternation, the optional short session, the Monday
question, return-from-break, deload and progression from `log ...`."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone

from tests.lines.test_lines import core
from tests.obedience.test_obedience import MORNING, U, World
from training.plan import EXERCISES
from training.service import DELOAD_EVERY_WEEKS, TrainingPlan

SATURDAY, SUNDAY, MONDAY, THURSDAY, FRIDAY = date(2026, 11, 21), date(2026, 11, 22), date(2026, 11, 16), date(2026, 11, 19), date(2026, 11, 20)


def plan(tmp_path, free=lambda at: 8 <= at.hour < 22, busy=()):
    """`busy`: the plan's busy weekdays (the owner's plan has Tuesday since 2026-12-01; most tests here predate it)."""
    from dataclasses import replace

    from training.plan import OWNER_PLAN
    return TrainingPlan(core(tmp_path), user_id=U, free_time=free, today=lambda now: now.date(), plan=replace(OWNER_PLAN, legs_day=5, upper_day=6, short_days=(0, 3), busy_days=busy, short_kinds=()))   # the week these tests were written for


def test_the_week(tmp_path) -> None:
    p = plan(tmp_path)
    assert p.day_task(FRIDAY) is None and p.day_task(date(2026, 11, 17)) is None          # no session Tuesday or Friday
    sat = p.day_task(SATURDAY)
    assert sat.key == "training:legs_a" and not sat.optional and "Back squat" in sat.details
    assert sat.text.startswith("Workout done:") and "Photo of the gym only." in sat.text and "code" not in sat.text and len(sat.text) <= 200
    sun = p.day_task(SUNDAY)
    assert sun.key == "training:upper" and "Warm-up: one set of bench with 60 kg." in sun.details
    assert p.day_task(SATURDAY + timedelta(days=7)).key == "training:legs_b"              # A and B alternate


def test_the_short_session_is_thursday_unless_he_picks_monday(tmp_path) -> None:
    p = plan(tmp_path)
    assert p.day_task(MONDAY) is None
    thu = p.day_task(THURSDAY)                                                             # ISO week 47: odd, so legs
    assert thu.optional and thu.key == "training:short:legs_a_short" and "optional" in thu.details
    p.tick(datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc))                              # next Monday, week 48 (even: upper)
    with p._core.transaction() as tx:
        row = tx.fetch_one("SELECT id FROM training_weeks")
        note = tx.fetch_one("SELECT text, actions_json FROM notifications WHERE kind = 'training'")
    assert "upper body" in note["text"] and "Today" in note["actions_json"]
    assert p.press(user_id=U, row_id=row["id"], action="mon", now=MORNING).startswith("Today")
    assert p.press(user_id=U, row_id=row["id"], action="thu", now=MORNING) == "That's already decided for this week."
    assert p.day_task(date(2026, 11, 23)).key == "training:short:upper_short" and p.day_task(date(2026, 11, 26)) is None


def test_back_after_a_break_and_deload(tmp_path) -> None:
    p = plan(tmp_path)
    first = p.day_task(SATURDAY)
    assert "Back squat: 3 x 8-10, 95 kg" in first.details and "back after a break" in first.details
    p.day_task(SATURDAY + timedelta(days=7))
    third = p.day_task(SATURDAY + timedelta(days=14))
    assert "Back squat: 4 x 8-10, 105 kg" in third.details
    deload = p.day_task(SATURDAY + timedelta(days=7 * (DELOAD_EVERY_WEEKS - 1)))
    assert "deload week" in deload.details


def test_a_long_break_makes_that_part_lighter(tmp_path) -> None:
    p = plan(tmp_path)
    for week in range(3):
        p.day_task(SATURDAY + timedelta(days=7 * week))
    p.done_on = lambda d: d <= (SATURDAY + timedelta(days=14)).isoformat()
    soon = p.day_task(SATURDAY + timedelta(days=21))
    assert "back after a break" not in soon.details
    late = p.day_task(SATURDAY + timedelta(days=35))
    assert "back after a break: lighter" in late.details


def test_progression_from_logs(tmp_path) -> None:
    p = plan(tmp_path)
    assert p.log(U, "log squat 105 4x9", MORNING).text == "Logged: Back squat. Stay at this weight until every set reaches 10."
    assert p.weight("squat") == 105
    assert "next time 107.5 kg" in p.log(U, "log squat 105 10,10,10,10", MORNING).text
    assert p.weight("squat") == 107.5
    assert "next time 22.5 per hand" in p.log(U, "log incline 20 12,12,12", MORNING).text
    assert "make it harder" in p.log(U, "log pullups 8,8,8", MORNING).text
    assert "How much weight?" in p.log(U, "log bench 3x8", MORNING).text
    assert "couldn't read" in p.log(U, "log something odd", MORNING).text
    assert p.log(U, "hello", MORNING) is None and p.log("someone", "log squat 100 4x9", MORNING) is None
    p.day_task(SATURDAY)
    p.day_task(SATURDAY + timedelta(days=7))                                               # the two return-from-break leg days
    assert "Back squat: 4 x 8-10, 107.5 kg" in p.day_task(SATURDAY + timedelta(days=14)).details


def test_the_session_is_the_days_obedience_task_and_the_short_one_is_optional(tmp_path) -> None:
    import dataclasses
    w = World(tmp_path)
    tp = TrainingPlan(w.core, user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date())
    w.tasks._ports = dataclasses.replace(w.tasks._ports, training=tp.day_task, training_tick=tp.tick)
    sat = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)                                 # Friday: his leg day since 2026-12-01
    w.tasks.tick(sat)
    row = w.row()
    assert row["catalog_key"] == "training:legs_a" and row["details"] and w.due() == sat + timedelta(minutes=15)
    w.tasks.tick(w.due())
    row = w.row()
    assert row["status"] == "assigned" and row["deadline"] >= "2026-11-20T21:"            # due by the end of free time
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT text FROM notifications WHERE kind = 'obedience_task'")
    assert note["text"].startswith("Today's training:") and "Back squat" in note["text"]
    (tmp_path / "thu").mkdir()
    w2 = World(tmp_path / "thu")
    tp2 = TrainingPlan(w2.core, user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date())
    w2.tasks._ports = dataclasses.replace(w2.tasks._ports, training=tp2.day_task)
    thu = datetime(2026, 11, 19, 9, 0, tzinfo=timezone.utc)
    w2.tasks.tick(thu)
    w2.tasks.tick(w2.due())
    w2.tasks.tick(thu.replace(hour=23))                                                    # never sent: skipped, no consequence
    assert w2.row()["status"] == "skipped" and w2.failures == []


def test_every_exercise_is_complete() -> None:
    for ex in EXERCISES.values():
        # Owner, 2026-12-06: his own pec deck is one set ("1 x 8-12").
        assert ex.low <= ex.high and ex.sets >= (1 if ex.key == "pec_deck" else 2) and ex.unit in ("kg", "kg/hand", "plates", "bw")
        # Owner, 2026-12-06: pull-ups carry added weight (a plate), so they step like the bar; other body-weight work has no step.
        assert ex.step > 0 if ex.unit != "bw" or ex.key == "pullups" else ex.step == 0
    assert random  # imported for parity with the obedience tests


def test_the_exercise_key_with_an_underscore_and_the_cable_steps(tmp_path) -> None:
    """Bug fixes 2026-11-16: `log cable_row` was not understood; the triceps cable stack moves in 4 kg steps."""
    from training.plan import EXERCISES
    assert EXERCISES["triceps"].step == 4 and EXERCISES["cable_row"].step == 4
    from training.plan import OWNER_PLAN
    from training.service import _parse_entry
    assert _parse_entry(OWNER_PLAN, "cable_row 34 12,12")[0] == "cable_row"
    assert _parse_entry(OWNER_PLAN, "cable row 34 12,12")[0] == "cable_row"



def test_an_extra_session_on_demand(tmp_path) -> None:
    """Owner, 2026-11-16: "I've already done the 3 this week but I have time today, so I can do the fourth"."""
    from training.service import get_planned_sessions
    p = plan(tmp_path)
    tue = datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)                                 # week 47: odd, the short session is legs
    assert p.extra(U, "hello", tue) is None and p.extra("someone", "extra training", tue) is None
    reply = p.extra(U, "Extra training", tue)
    assert "upper body" in reply.text
    task = p.day_task(date(2026, 11, 17))
    assert task.optional and task.key == "training:short:upper_short"
    assert "One a week" in p.extra(U, "extra workout", datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)).text
    assert p.day_task(THURSDAY).key == "training:short:legs_a_short"                         # the week's own short session stays
    assert "2026-11-17" not in get_planned_sessions(p._core, U, "2026-11-16", "2026-11-22")  # never part of the week bonus
    assert "2026-11-19" in get_planned_sessions(p._core, U, "2026-11-16", "2026-11-22")


def test_an_extra_session_is_never_legs_too_close_to_a_leg_day(tmp_path) -> None:
    p = plan(tmp_path)
    p.day_task(SATURDAY)                                                                   # legs on Saturday 21 Nov
    assert "legs" in p.extra(U, "extra training", datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)).text
    p2 = plan(tmp_path / "b")
    p2.day_task(date(2026, 11, 28))                                                        # ...but not on the Friday before the leg day
    assert "upper body" in p2.extra(U, "extra training", datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)).text


def test_no_extra_session_on_a_training_day_or_when_todays_task_is_out(tmp_path) -> None:
    p = plan(tmp_path)
    assert "already have a session" in p.extra(U, "extra training", datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)).text
    p.today_open = lambda now: False
    assert "already out" in p.extra(U, "extra training", datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)).text
    assert p.day_task(date(2026, 11, 17)) is None


def test_a_moved_session_keeps_the_extra_free(tmp_path) -> None:
    """Owner, 2026-11-16: Monday's short leg session moved to Tuesday must not use up the week's `extra training`."""
    from training.service import get_planned_sessions
    p = plan(tmp_path)
    with p._core.transaction() as tx:
        tx.execute("INSERT INTO training_weeks (id, user_id, iso_week, short_day, asked_at, moved_date, moved_kind) "
                   "VALUES ('w', ?, '2026-W47', 'mon', NULL, '2026-11-17', 'legs')", (U,))
    assert p.day_task(date(2026, 11, 17)).key == "training:short:legs_a_short"
    assert "2026-11-17" in get_planned_sessions(p._core, U, "2026-11-16", "2026-11-22")     # still one of the week's sessions
    assert "upper body" in p.extra(U, "extra training", datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)).text


def test_a_leg_day_he_never_did_does_not_count(tmp_path) -> None:
    """Live, 2026-11-28: short A done on 17 Nov, B skipped on 21 Nov (unlocked, no free slot). Saturday 28 Nov came as a full "Leg day A"
    instead of B, and without the return-from-break loads, because the skipped B counted as done."""
    p = plan(tmp_path)
    done = {"2026-11-14"}
    p.done_on = lambda d: d in done
    first = p.day_task(date(2026, 11, 14))                                                 # legs A, done
    assert first.key == "training:legs_a" and "back after a break" in first.details
    second = p.day_task(SATURDAY)                                                          # legs B, never done
    assert second.key == "training:legs_b" and "back after a break" in second.details
    third = p.day_task(SATURDAY + timedelta(days=7))
    assert third.key == "training:legs_b" and "back after a break" in third.details        # B again, still the 2nd leg day back
    done.add((SATURDAY + timedelta(days=7)).isoformat())
    fourth = p.day_task(SATURDAY + timedelta(days=14))
    assert fourth.key == "training:legs_a" and "back after a break" not in fourth.details


def test_a_leg_day_recorded_as_the_other_one(tmp_path) -> None:
    """Owner, 2026-11-28: the task went out as A, he did B: recorded as B once, so the next Saturday is A."""
    p = plan(tmp_path)
    p.done_on = lambda d: True
    p.day_task(SATURDAY)                                                                  # A
    assert p.correct_session(SATURDAY, "legs_b", reason="t", now=datetime(2026, 11, 21, 12, tzinfo=timezone.utc))
    assert not p.correct_session(SATURDAY, "legs_b", reason="t", now=datetime(2026, 11, 21, 12, tzinfo=timezone.utc))
    assert not p.correct_session(SUNDAY, "legs_b", reason="t", now=datetime(2026, 11, 21, 12, tzinfo=timezone.utc))   # upper: never
    assert p.day_task(SATURDAY + timedelta(days=7)).key == "training:legs_a"


def test_the_glute_ham_raise_is_named_as_in_his_app(tmp_path) -> None:
    """Owner, 2026-11-28: "nordic curl in my app is as glute ham raise"."""
    from training.plan import ALIASES
    assert EXERCISES["nordic"].name.startswith("Glute ham raise")
    assert ALIASES["glute ham raise"] == ALIASES["ghr"] == ALIASES["nordic curl"] == "nordic"
    p = plan(tmp_path)
    p.day_task(SATURDAY)                                                                   # A
    assert "Glute ham raise" in p.day_task(SATURDAY + timedelta(days=7)).details            # B


def test_a_skipped_short_session_comes_again_the_next_week(tmp_path) -> None:
    """Owner, 2026-11-30 ("Yes, skipped legs week stays legs"): the short session alternates with what he did, not with the calendar week."""
    p = plan(tmp_path)
    done = set()
    p.done_on = lambda d: d in done
    thu = date(2026, 12, 10)                                     # the first week under the rule (ISO week 50: no history, so upper)
    assert "upper" in p.day_task(thu).key
    assert "upper" in p.day_task(thu + timedelta(days=7)).key     # skipped: upper again, although week 51 is odd
    done.add((thu + timedelta(days=7)).isoformat())
    assert "legs" in p.day_task(thu + timedelta(days=14)).key     # done: now legs
    assert "legs" in p.day_task(thu + timedelta(days=21)).key     # skipped legs week stays legs


def test_an_excused_full_session_is_made_up_within_three_days(tmp_path) -> None:
    """Owner, 2026-11-30 ("Owed make-up session"): 21/22/28 Nov skipped or taken off for plans simply vanished."""
    p = plan(tmp_path)
    outcomes = {}
    p.done_on = lambda d: outcomes.get(d, {}).get("status") == "passed"
    p.outcome_on = lambda d: outcomes.get(d)
    sunday = date(2026, 12, 6)
    assert p.day_task(sunday).key == "training:upper"
    outcomes[sunday.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    monday = sunday + timedelta(days=1)                       # Monday has no session of its own (the short one is Thursday)
    made_up = p.day_task(monday)
    assert made_up.key == "training:upper" and not made_up.optional and "Make-up for the session of Sun 06 Dec" in made_up.details
    outcomes[monday.isoformat()] = {"status": "passed", "outcome": "verified"}
    assert p.day_task(monday + timedelta(days=1)) is None     # once only


def test_a_health_cancel_or_a_miss_is_never_made_up(tmp_path) -> None:
    p = plan(tmp_path)
    outcomes = {}
    p.outcome_on = lambda d: outcomes.get(d)
    sunday = date(2026, 12, 6)
    p.day_task(sunday)
    outcomes[sunday.isoformat()] = {"status": "cancelled", "outcome": "health_or_safety"}
    assert p.day_task(sunday + timedelta(days=1)) is None
    outcomes[sunday.isoformat()] = {"status": "failed", "outcome": "missed"}
    assert p.day_task(sunday + timedelta(days=1)) is None


def test_a_make_up_without_free_time_tries_the_next_day_and_legs_keep_their_distance(tmp_path) -> None:
    p = plan(tmp_path)
    outcomes = {}
    p.outcome_on = lambda d: outcomes.get(d)
    p.done_on = lambda d: False
    saturday = date(2026, 12, 5)
    assert p.day_task(saturday).key.startswith("training:legs")
    outcomes[saturday.isoformat()] = {"status": "skipped", "outcome": "no_free_slot"}
    sunday = saturday + timedelta(days=1)
    p.day_task(sunday)                                        # Sunday is the upper day; done
    outcomes[sunday.isoformat()] = {"status": "passed", "outcome": "verified"}
    monday = sunday + timedelta(days=1)
    first = p.day_task(monday)
    assert first.key.startswith("training:legs") and "Make-up" in first.details
    outcomes[monday.isoformat()] = {"status": "skipped", "outcome": "no_free_slot"}
    assert "Make-up" in p.day_task(monday + timedelta(days=1)).details          # Tuesday: the next try, still within 3 days
    outcomes[(monday + timedelta(days=1)).isoformat()] = {"status": "skipped", "outcome": "no_free_slot"}
    # Owner, 2026-12-01 ("Count usable days"): excused tries do not use up the limit, so Wednesday is still the make-up...
    assert "Make-up" in p.day_task(monday + timedelta(days=2)).details
    outcomes[(monday + timedelta(days=2)).isoformat()] = {"status": "failed", "outcome": "missed"}
    thursday = p.day_task(monday + timedelta(days=3))                           # ...and once tried for real, it is never made up again
    assert thursday is None or "Make-up" not in thursday.details


def test_tuesday_never_gets_a_make_up_or_an_extra_and_the_limit_counts_usable_days(tmp_path) -> None:
    """Owner, 2026-12-01: "I don't have time in Tuesdays"; "Never on Tuesday"; "Count usable days". Live: Saturday 28 Nov's leg day was
    cancelled for plans, Sunday had its own session, Monday 30 Nov could have held it, Tuesday 1 Dec is busy: Wednesday 2 Dec is the make-up."""
    p = plan(tmp_path, busy=(1,))
    outcomes = {}
    p.outcome_on = lambda d: outcomes.get(d)
    p.done_on = lambda d: False
    saturday = date(2026, 11, 28)
    p.day_task(saturday)
    outcomes[saturday.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    p.day_task(saturday + timedelta(days=1))
    outcomes["2026-11-29"] = {"status": "passed", "outcome": "verified"}
    assert p.day_task(date(2026, 12, 1)) is None                                 # Tuesday: never
    wednesday = p.day_task(date(2026, 12, 2))
    assert wednesday is not None and "Make-up" in wednesday.details
    assert "no time" in p.extra(U, "extra training", datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)).text   # a Tuesday



def test_his_week_since_2026_12_01(tmp_path) -> None:
    """Owner, 2026-12-01 ("the sessions built rn are good, I just need to change when to do them"): legs Friday, upper Saturday, short Monday
    or Thursday (upper on the Thursday before Friday's legs), never Tuesday, Wednesday or Sunday; a make-up lapses at the next session of its kind."""
    dec_01 = _dec_01_plan()
    assert (dec_01.legs_day, dec_01.upper_day, dec_01.short_days, dec_01.busy_days) == (4, 5, (0, 3), (1, 2, 6))
    p = TrainingPlan(core(tmp_path), user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date(), plan=dec_01)
    outcomes = {}
    p.outcome_on = lambda d: outcomes.get(d)
    p.done_on = lambda d: False
    fri, sat = date(2026, 12, 4), date(2026, 12, 5)
    assert p.day_task(fri).key.startswith("training:legs") and p.day_task(sat).key == "training:upper"
    for d in (date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 6)):
        assert p.day_task(d) is None
    thursday = p.day_task(date(2026, 12, 10))
    assert thursday is None or "legs" not in thursday.key                  # never legs the day before the leg day
    outcomes[fri.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    outcomes[sat.isoformat()] = {"status": "passed", "outcome": "verified"}
    monday = p.day_task(date(2026, 12, 7))
    assert monday is not None and "Make-up" in monday.details               # Friday's legs, made up on Monday
    p2 = TrainingPlan(core(tmp_path / "b"), user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date(), plan=dec_01)
    p2.outcome_on, p2.done_on = (lambda d: {"status": "cancelled", "outcome": "plans"} if d == "2026-12-04" else None), (lambda d: False)
    p2.day_task(fri)
    p2.day_task(sat)
    p2.day_task(date(2026, 12, 11))                                          # the next Friday's own leg day
    later = p2.day_task(date(2026, 12, 14))
    assert later is None or "Make-up" not in later.details                  # no catching up a week later


def test_a_plain_wish_to_train_is_answered_from_the_plan(tmp_path) -> None:
    """Live, 2026-12-03 07:52: "I wanna workout today" went to the model, which said to "go for a run" on a day with a session planned.
    Answered by code now, read-only: only `extra training` adds a session."""
    from training.service import wants_to_train
    assert wants_to_train("I wanna workout today") and wants_to_train("Can I train?") and wants_to_train("Chci dneska cvičit.")
    assert not wants_to_train("I want to work out tomorrow")
    assert not wants_to_train("I wanna workout today but my knee hurts, so maybe not, what do you think")
    p = plan(tmp_path)
    sat = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)
    p.today_open = lambda now: True
    assert "Today already has a session: Leg day A" in p.extra(U, "I wanna workout today", sat).text
    p.today_open = lambda now: False
    assert "details are in today's task" in p.extra(U, "Can I work out today?", sat).text
    p.done_on = lambda d: True
    assert "already done" in p.extra(U, "i want to train", sat).text
    p.today_open, p.done_on = (lambda now: True), None
    tue = datetime(2026, 11, 17, 9, 0, tzinfo=timezone.utc)
    reply = p.extra(U, "I wanna workout today", tue).text
    assert "send `extra training`" in reply and "Your next full session is Saturday: Leg day A." in reply
    with p._core.transaction() as tx:
        assert tx.fetch_all("SELECT * FROM training_weeks") == [] and tx.fetch_all("SELECT * FROM training_sessions") == []   # nothing planned
    busy = plan(tmp_path / "busy", busy=(1,))
    assert "no-training days, so it can't count" in busy.extra(U, "I want to work out today", tue).text


def _dec_01_plan():
    """His week from 2026-12-01 to 2026-12-06 (legs Friday, upper Saturday, one short session Monday or Thursday): the make-up tests were
    written for it, and the mechanics they test are the same in the week after it (D135)."""
    from dataclasses import replace
    from training.plan import OWNER_PLAN
    return replace(OWNER_PLAN, upper_day=5, busy_days=(1, 2, 6), short_kinds=())


def _his_plan(tmp_path, outcomes):
    p = TrainingPlan(core(tmp_path), user_id=U, free_time=lambda at: 8 <= at.hour < 22, today=lambda now: now.date(), plan=_dec_01_plan())
    p.outcome_on = lambda d: outcomes.get(d)
    p.done_on = lambda d: outcomes.get(d, {}).get("status") == "passed"
    return p


def test_plans_move_the_workout_until_it_is_done(tmp_path) -> None:
    """D114 (owner, 2026-12-05, "Plans move it"). Live: 4 Dec's leg day fell to an exemption and 5 Dec's upper day to a date; under the
    old 3-usable-day rule only Monday could hold one of them. Now Monday takes the legs and Thursday's optional short session gives way to
    the upper body."""
    outcomes = {}
    p = _his_plan(tmp_path, outcomes)
    fri, sat = date(2026, 12, 4), date(2026, 12, 5)
    p.day_task(fri)
    p.day_task(sat)
    outcomes[fri.isoformat()] = {"status": "cancelled", "outcome": "exemption"}
    outcomes[sat.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    monday = p.day_task(date(2026, 12, 7))
    assert monday.key.startswith("training:legs") and "Make-up for the session of Fri 04 Dec" in monday.details
    outcomes["2026-12-07"] = {"status": "passed", "outcome": "verified"}
    thursday = p.day_task(date(2026, 12, 10))
    assert thursday.key == "training:upper" and not thursday.optional and "Make-up for the session of Sat 05 Dec" in thursday.details


def test_plans_on_the_make_up_move_it_again(tmp_path) -> None:
    outcomes = {"2026-12-04": {"status": "passed", "outcome": "verified"}}
    p = _his_plan(tmp_path, outcomes)
    p.day_task(date(2026, 12, 4))
    p.day_task(date(2026, 12, 5))
    outcomes["2026-12-05"] = {"status": "cancelled", "outcome": "plans"}
    assert "Make-up" in p.day_task(date(2026, 12, 7)).details                      # Monday
    outcomes["2026-12-07"] = {"status": "cancelled", "outcome": "plans"}
    assert "Make-up for the session of Sat 05 Dec" in p.day_task(date(2026, 12, 10)).details    # plans again: Thursday
    outcomes["2026-12-10"] = {"status": "cancelled", "outcome": "plans"}
    assert p.day_task(date(2026, 12, 12)).key == "training:upper"                  # the next upper day is its own session...
    later = p.day_task(date(2026, 12, 14))
    assert later is None or "Make-up" not in later.details                         # ...and the old one is no longer owed


def test_a_make_up_never_comes_after_its_week(tmp_path) -> None:
    from training.service import MAKEUP_WINDOW_DAYS
    assert MAKEUP_WINDOW_DAYS == 7
    outcomes = {}
    p = plan(tmp_path)                                                            # legs Saturday, upper Sunday, short Monday/Thursday
    p.outcome_on, p.done_on = (lambda d: outcomes.get(d)), (lambda d: False)
    sunday = date(2026, 12, 6)
    p.day_task(sunday)
    outcomes[sunday.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    for ahead in range(1, 7):                                                     # plans every day of the week after
        d = sunday + timedelta(days=ahead)
        task = p.day_task(d)
        if task is not None and "Make-up" in task.details:
            outcomes[d.isoformat()] = {"status": "cancelled", "outcome": "plans"}
    assert p.day_task(sunday + timedelta(days=8)) is None or "Make-up" not in p.day_task(sunday + timedelta(days=8)).details


def test_the_plans_button_says_the_workout_moves() -> None:
    import inspect

    from obedience import service
    assert "workout moves" in service.PLANS_DONE_TRAINING and "training:short:" in inspect.getsource(service.ObedienceTasks._plans)
