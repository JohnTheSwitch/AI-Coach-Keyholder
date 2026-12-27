# training

His training plan in the bot (owner, 2026-11-15: "I built it to help me workout"; work queue Q4c; migration 071). The plan is the one written
on 2026-11-14 in his workout chat (`plan.py`: exercises, sets, rep ranges, start weights, steps).

- **Schedule:** Saturday full leg day (A front of the thighs / B back of the thighs and glutes, alternating); Sunday full upper body in
  supersets; one short session on Monday or Thursday (legs in an odd ISO week, upper body in an even one). On Monday the bot asks which
  day; no answer means Thursday. No legs on Friday or Sunday.
- **An extra session on demand (owner, 2026-11-16):** `extra training` (also `extra workout`, `trénink navíc`) on a day without a
  session, before that day's task is out, makes today's task one more short session, at most one a week. It balances the week as in his
  workout chat's four-a-week version (upper body when the week's short session is legs, and the other way round), but never legs within
  2 days of another leg day, on a Friday or on a Sunday. Optional like every short session: verified it earns +0.08, skipped it costs
  nothing, and it is never part of the week bonus. Stored in `training_weeks.extra_date/extra_kind` (migration 089); event
  `training.extra_requested`.
- **The session is that day's obedience task** (it replaces the erotic one): the DM shows every exercise with sets, reps, his current
  weight and rest; proof is a Chaster photo of the day's training log with the code, due by the end of free time.
- **Full sessions are mandatory** (missed = asked to explain, unexplained = a Warning and 20 lines). **The short session is optional**:
  missing it is "skipped", no consequence.
- **Progression:** `log squat 105 4x9` or `log squat 105 10,10,9,10` (`log pullups 8,8,7` for body weight). Every set at the top of the
  range = +2.5 kg next time (one plate on the leg machines, 4 kg on the cable stack); body-weight work: "make it harder". The first two
  leg days run the return-from-break rule (squat 95 kg, the rest -10 %, one set fewer); every 7th week is a deload week (half the sets).
  After 14 days without legs or without upper body (verified or logged), that part's next session is lighter the same way (2026-12-27).
- **Everything he does can be logged (D129, owner 2026-12-06: "make sure that every workout can be fully and properly logged, even the
  weighted pull ups"):** sets at different weights (`log bench 75x5 75x4 60x10`: one `training_logs` row per weight; the heaviest weight's
  sets decide the progression, lighter ones are warm-up or back-off sets; a single `3x8` is still sets x reps unless the first number can
  only be a weight: over 10, a decimal, `+` or `kg`); added weight on body-weight work (`log pullups +15 7,6,5`: the session shows "body
  weight + 15 kg", every set at 8 adds 2.5 kg, a log without a weight means body weight only); exercises outside the plan (`log dips
  10,8`: kept in his history, no weight to follow); and a whole workout in one message (a first line `log` and one exercise per line, or
  every line starting with `log`; one reply line each).
- **His pec deck (owner, 2026-12-06: "I added the pec decks myself and want them to be there"; chose "1 x 8-12"):** `pec_deck`,
  Pec deck fly, 1 x 8-12 from 18 kg, +4 kg at the top, in the full upper session after the curls (not the short one).

Tables (written only by `service.py`): `training_sessions`, `training_weights`, `training_logs`, `training_weeks`. Events:
`training.session_planned`, `training.short_day_chosen`, `training.sets_logged`. Wired through `system/obedience_wiring.py`; the Monday
buttons through `system/dm_actions.TrainingDm` (scope `training`); `log ...` is read in `ApplicationService` before any model.

**Training earns tokens (owner, 2026-11-15).** A session verified in Chaster adds +0.15 (full) or +0.08 (short) to the token pool on a day without a confirmed incident (`system/daily_evaluation.TRAINING_BONUS`, read through `obedience.service.get_verified_training`), and on a day with goals it counts as one more kept item. `TrainingPlan.is_training_day` tells the coach not to propose a separate workout commitment that day.

**Week and progression bonuses (owner, 2026-11-15).** Sunday: +0.10 when every session the plan gave that week (`get_planned_sessions`) was verified; one cancelled for health or an exemption, or skipped for lack of a free slot, is excused; at least two must count. Each logged top set that earned a weight increase (`get_raises`) adds +0.05, at most +0.10 a day, only on a day with a verified session, one per exercise and never at a lighter weight than an earlier log.

**A moved short session (owner, 2026-11-16; migration 090):** `training_weeks.moved_date/moved_kind` hold a short session moved to another
day (filed by Claude on his request; Monday 16 Nov's leg day to Tuesday). It has its own slot, so the week's `extra training` stays free,
and it stays one of the week's planned sessions for the week bonus.

## Another wearer (owner, 2026-11-17)

`TrainingPlan(plan=...)` takes a `training.plan.Plan` or a callable returning one. The owner's is `OWNER_PLAN`; another wearer gets only their own approved plan (`custom_tasks/`, `plan_from_json`), and with none there is no session, no `log` and no `extra training`. Its days are its own (`Plan.legs_day`, `upper_day`, `short_days`; JSON `schedule`).

## Make-ups and the short session's kind (owner, 2026-11-30)

- **Make-up** ("Owed make-up session", "Nothing extra"): a full session that did not happen for an excused reason (no free slot, plans, an
  exemption) comes back within `MAKEUP_WINDOW_DAYS` (7 calendar days, D114; was 3 usable days) on the first day without a full session of
  its own (it takes the week's optional short session's day); never legs the day before or on a leg
  day, the upper day, or within 2 days of a done leg day. It is not optional: missing it counts as a missed task. Health or safety cancels it
  and is never made up; a short session is optional and never made up. `training_sessions.makeup_of` (migration 105) names the date it makes up.
- **Short session kind** ("Yes, skipped legs week stays legs"): from 7 Dec (`SHORT_BY_DONE_FROM`), the other kind after a short session he
  did, the same kind after one he skipped. Before that, and with no short session yet: odd ISO week = legs.

## Plans move the workout (owner, 2026-12-05, D114: "Plans move it")

Live: no workout was verified from 17 Nov to 5 Dec; 3 of 8 sessions were taken off for plans and, with Tuesday, Wednesday and Sunday busy,
the 3-usable-day make-up rarely found a day. Plans still cost nothing. A full session that fell to plans, an exemption or no free time keeps
coming back on the next free day, also when plans hit the make-up again, until it is done or 7 calendar days have passed since the day it was
planned for; an owed make-up takes the day of the week's optional short session. It still ends once the next regular session of its kind
comes, and a real miss still ends it. The "I have plans" reply on a full training day says the workout moves.

## "I want to work out today" (D113)

Live, 3 Dec: "I wanna workout today" went to the model, which said to "go for a run" although a short session was planned that day. A short
wish to train today (`wants_to_train`, English and Czech; "tomorrow" or a longer message is left to the model) is answered by code from the
plan: today's session and where its details are, that it's already done, or, on a day without one, how to make it count (`extra training`)
or why it can't (a busy day, today's task already out, the extra used). It never plans anything itself.


## Forecast of a make-up's day (D126, owner 2026-12-06)

`next_makeup_day(origin, after)` (read-only): the day after `after` on which the excused full session of `origin` is expected as a make-up,
following `_makeup_for`; None when its week runs out, the next session of its kind comes first, or an older owed session takes the days.
`makeup_origin(day)`: the date a make-up day makes up. Used by obedience to name the day (obedience/README.md).

## Workouts the bot never saw (D128, owner 2026-12-06)

The PC slept through 22 Nov's upper day, so the bot skipped it and never saw the workout his app recorded ("Make the system know about this
workout and change everything that would change the behavioral long term"). `log_past(at, line, reason, now)` (Claude's `training-log`)
files a `log` line for the moment it was done: the current weight follows unless a newer log of that exercise exists, and a raise filed for
a past day pays nothing because that day's evaluation has run. Never in the future; body-weight work takes no weight. The session itself is
counted with Claude's `training-credit` (obedience/README.md).

## A workout can be the day's task (D130, owner 2026-12-06)

"I don't want an obedience task today, I have a workout" (a busy Sunday; chose "Workout is today's task"): Claude's `training-today` files
the owed full session as today's make-up even on a busy day (`set_makeup(..., busy_ok=True)`; `_makeup_for` reads a filed make-up before the
busy-day rule) and obedience turns today's task into it while it is only planned or the alone question is unanswered. The proof and the
consequences are a make-up's; it is not owed again later in the week.

## His week from 7 Dec (D135, owner 2026-12-06)

Saturday is for dates now: legs Friday, upper body Sunday, no session on Tuesday, Wednesday or Saturday. `Plan.short_kinds` gives Monday its own
short leg session and Thursday its own short upper-body one, both optional every week; with it there is no Monday question and no alternating
kind (a plan without it keeps the one-a-week short session). A make-up takes only a short day of its own kind ("Same split"): a missed leg day
comes back on Monday, a missed upper day on Thursday. The Sunday week bonus (`system/daily_evaluation.py::_week_complete`) needs every full
session plus at least one short one; skipping a short session costs nothing else.

## Another wearer's plan, end to end (D172, 2026-12-10)

- **Units:** `lb` and `lb/hand` beside kilograms, `band` (no weight) and `min` (the reps are minutes; rest `-` shows none). A step of 0 means there is no heavier weight: at the top of the
  range they are told to make it harder. `Plan.mass` is the unit of weight added to body weight.
- **The answer to the plan** (`custom_tasks/service.py` `plan_buttons`, `system/wearer_everyday.py` `_about_the_plan`): the whole plan arrives with three answers, also understood in their
  own words while it waits (`about_the_plan`). Yes approves it and switches the workouts on. "Change something" takes their next words (`TrainingInterview.want_change`, migration 125)
  and tells the keyholder; `tenants limits` shows them, and a new `tenants training-propose` sends the next version.
- **When:** `Ports.workout_time` lets their session come any time outside quiet hours, so it is there in the morning and due by the end of the day, also on a work day and while somebody is
  home. The owner's own sessions still come at the start of his free time.
- **Reporting without commands:** `entries_in_words` finds the plan's exercises and their sets in an ordinary message, `log_in_words` keeps them (a weight they leave out is the plan's), and
  "done" beside them closes the session (`says_session_done`). `log ...` still works.

## How an exercise is done (D173, 2026-12-11)

`how_to.py` holds three short sentences per exercise, found by its name. Another wearer reads them under the first session that contains the exercise (`_first_time`), and whenever they ask
("How do I do a dead bug?", `system/wearer_everyday.py` `_how`), also while the plan still waits for their answer. Fixed text on purpose: the model never gives form advice here, and an
exercise that isn't in the list gets no instructions.

## A training day that goes wrong (D174, 2026-12-11)

For another wearer, in their own words (`system/wearer_requests.py` `says_unwell`, `says_no_time`; handled in `system/wearer_everyday.py`): hurt or ill takes today's
session off as a health need, also before it was given (`ObedienceTasks.rest_today`), and it doesn't come back. No time offers the same move as "I have plans"
(`move_offer`); only the button moves it. An optional short session is simply left out. In a report the number may also come first ("20 minutes on the treadmill").

## The owner in ordinary words (D178, 2026-12-11)

`system/owner_everyday.py` reads his sets from a sentence with the same reader (`log_in_words`); the photo in Chaster still decides whether a session counts. A weight after the
exercise ("3x8 bench press at 77.5 kg") and added weight ("pull-ups +15 kg 7, 6, 5") are kept for everybody. `how_to.py` covers every exercise of his plan.
