# obedience

Daily obedience tasks (owner, 2026-11-14; work queue Q4b; migration 069): "a strict keyholder that would make me an obedient slave".

- **One task a day** at a random moment in free time (never quiet hours or work hours), chosen on the day's first pass in free time.
- **Closed catalogue** (`CATALOG`) using only the owner's own gear: metal plugs, the vibrating plug, two suction-cup dildos, the cotton and
  hemp ropes, the cuffs; no workout tasks: owner, 2026-11-17, "I just wanted erotic tasks" (the 1-in-4 workout task from 14 Nov was never approved; `WORKOUT_SHARE` is 0, the catalogue stays for later; the gym training plan is separate and unchanged).
- **Shown as a Chaster task:** a photo with Chaster's code, judged by the community, within 60 minutes. Every text says what the photo
  shows and only that: never his face or anything he could be recognised by.
- **Mandatory:** not done in time, late, or the photo rejected -> asked to explain (infractions path, the same judge); unexplained =
  `OBEDIENCE_TASK_MISSED`, a Warning-level incident (Trust and 20 lines: "I obey my keyholder's tasks.").
- **"I can't now (health or safety)"** cancels the task with no consequence (a stated need is believed, philosophy 3.9).
- **Limits, never crossed:** nothing public or outdoors; no strong pain; rope never around the neck, shears within reach, 20 minutes;
  cuffs with the key within reach; no gag task (a photo would show his face).
- **Chaster's one task slot:** a spot check goes first; a due obedience task goes before a sheet of lines; when the slot stays taken until
  free time ends, the day is skipped without consequence. A vote that never ends never counts against him.
- Never during a vacation or while the runtime is halted. The community review watch leaves these photos to this module.

Wiring: `system/obedience_wiring.py`; buttons through `system/dm_actions.ObedienceDm` (scope `obedience`). Table: `obedience_tasks`.
Events: `obedience.task_assigned`, `obedience.task_decided`.

**Plug ladder (owner, 2026-11-14).** About one erotic day in three is a plug task on `PLUG_LADDER` (sizes from the shop pages): Deep Diver
3.3 cm, clear Crushious Bijou 4.1 cm, glass Gildo No. 27 4.5 cm, Plug & Joy medium 5.5 cm, Wolf Rimfire S 6.0 cm. He moves up one rung only
after 3 verified wears on the current one, and only through plugs he owns (`owned`; the Gildo and the Plug & Joy are not bought yet, so the
ladder skips them until marked owned). Wearing time grows with each verified wear at a rung: 20, 30, 45, 60 minutes. Pain stops it with no
consequence.

**No task during a wear exemption (owner, 2026-11-14).** While a real wear exemption is in force (`ExemptionService.wear_exemption_in_force`,
kind `exemption`), nothing is planned or started, and an open task is cancelled with no consequence. A hygiene opening is NOT a wear
exemption: asking for one never cancels a task.
D219: asked "what is my task today?" meanwhile, the bot says there is no daily task while the exemption runs, and when it ends
(`system/self_report_wiring.exemption_until_reader`).
D220: today's tasks in the model's context forbid it to name, describe or guess a task not listed there (it once made one up while the
alone question was open).

**Variety (owner, 2026-11-14: "make the tasks so that it's not repetitive").** Most erotic days are composed from a pose (kneeling,
all fours, forehead to the floor, facing a wall, corner, face down) and one or two add-ons (the vibrating Deep Diver, blindfold, cuffs,
thighs tied, 'locked' on the thigh): about 60 combinations, never blindfolded in restraints, one restraint at a time. Nothing is repeated
within 14 days and the main gear never repeats two days running (plug sessions get a rest day between them; since 2026-11-17 anything in him counts as one gear: the ladder, the Deep Diver add-on, the plug extras and the push-ups with the Deep Diver). Workouts rotate through nine
from his home gym; heavy lifts never with a plug.

**Plug-training rules from research (2026-11-14):** warm up on the size below; short sessions that grow slowly (20 -> 60 minutes);
water-based lube on silicone (Deep Diver) and PVC (Plug & Joy, Rimfire); never numbing lube; never overnight (tasks only run in free time);
stop at pain or bleeding, and a plug task cancelled for health sends the next one a rung back down.

**Gear tags (owner, 2026-11-15; migration 073).** Every task names the gear it needs (`Task.needs`, keys of `GEAR`), also gear he does
not own yet (blindfold, collar, clamps, leather cuffs, padlocks, Gildo No. 27, Plug & Joy medium). A task is given only when he owns all of
it. Composed add-ons have variations in order of preference (`ADDONS`): eyes closed when there is no blindfold, the fluffy cuffs when there
are no leather ones. He keeps the list in the DM: `gear` shows it, `gear add <piece>` / `gear remove <piece>` change it (table
`obedience_gear`; a piece with no row keeps `DEFAULT_OWNED`, his inventory of 2026-11-14 minus the broken blindfold). The plug ladder counts
only plugs on the list. Event: `obedience.gear_changed`. Owner, 2026-11-16 (`features/`): with `workouts` off there is no training plan
and no workout task; with `erotic_tasks` off a day without a training session has no task. Owner, 2026-11-16: while locked, `gear remove` waits 24 hours and is
asked about (`opt_outs/`, key `gear:<piece>`); `gear remove <piece> broken` / `lost` / `never had` removes it at once (the reason is noted).
Owner, 2026-11-16 ("learning what you avoid"): a task he avoided in the last 28 days (postponed with "someone's around", or failed: missed,
late, rejected) comes back more often: its parts (pose, add-ons, plug ladder, extra, workout) weigh double in the draw (a cap, not a ratchet), and
it may return after 7 days instead of 14. The health-or-safety button, an exemption, no free slot and an unended vote never count.

**"Are you alone right now?" (owner, 2026-11-15; migration 073).** An erotic day is planned without a task (`ASK_KEY`). When its moment
comes and Chaster's slot is free, the bot asks (status `asking`): "I'm alone" gives the full version (up to 30 minutes, two add-ons,
self-bondage with locked leather cuffs, louder toys), "Not alone" a discreet one (one add-on, 15 minutes at most, the Deep Diver on its
lowest setting, nothing long to set up). Both are mandatory. Owner, 2026-11-16 23:00: no timer any more (it was 15 minutes, then the discreet version); the question waits for his answer, quiet hours included (a started task gets its usual deadline), and is a missed task (`unanswered`, the usual explanation path) when still unanswered at midnight. A later "I'm alone" while a discreet task is out and no photo is in swaps it for the full version (`_upgrade`: taken back in Chaster, a fresh deadline); never the other way round. "I can't now (health or
safety)" works while being asked too. A training day is not asked. Safety lines in the DM follow the gear (`safety_notes`): key and shears
within reach and never blindfolded while restrained; the collar loose enough for two fingers and never tied, clipped or locked to anything;
clamps off after 10 minutes at most. Events: `obedience.alone_asked`, `obedience.alone_answered`.
Owner, 2026-11-25: a rope tie (thighs) is held 20, 25 or 30 minutes (`ROPE_MINUTES`), because tying takes a while; a combination whose limits
can't reach 20 minutes (discreet, AirPods, clamps) is never given with rope. Every task time is a multiple of 5 (under 5 minutes excepted, and
the exact minutes left on "Try again (N min)", which have their own reason).
D216 (live, 2026-12-16): while the question is open, the wearer's own words answer it like the buttons (`alone_answer`, wired by
`system/plans_wiring.py`, before the chat model): "I'm alone now", "nobody's home", "jsem sám" are alone; "not alone", "someone's home" are
not. A bare "I'm ready" (2026-12-28) says neither, so the question is shown again in code. Anything else goes on as usual. D288 (live, 2026-12-23): a phone's curly apostrophe ("I’m alone") counts too, for every matcher
(`infrastructure/text.typed`, applied once in `ApplicationService`), and an answer that still got lost is taken from the messages at the next
pass (`_take_lost_answer`). Taken more than 15 minutes late, the task never counts as missed (`system/own_fault.py`).

**No writing on his body (owner, 2026-11-15):** the "'locked' written on your thigh" add-on was removed.

**Behind a closed door (owner, 2026-12-22; D271).** A wearer with hours alone set, on a day with none left: one quiet task (`DOOR_KEYS`) is offered in
their own check-in hours and shown before they choose (slot 7), one more when they ask (`door_now`, slot 8). Skipped or unanswered: no consequence.

**Limits talk (owner, 2026-11-15).** His own hard limits are unchanged (nothing public, nothing identifying, no strong pain); the
safety rules were agreed with him: blindfolded in cuffs only with the cuffs in front, 20 minutes at most (`blind_cuffs_vibe`: cuffs,
blindfold and the vibrating Deep Diver); behind the back (`cuffs_back`) only in the fluffy cuffs with the release lever tested first, and
blindfolded behind the back only after `BACK_BLIND_AFTER` (3) verified behind-back tasks; restraint time 30 minutes at most; wear tasks of
60 minutes to 2 hours without restraints while he does something else; the gag is never in Chaster's text, only in the DM (`Task.dm_note`,
"Only between us: ..."), never with restraints, 20 minutes at most; a decorative rope chest harness may be blindfolded, rope on the limbs
never. **Hidden Desire bondage harness** (`bondage_harness`, `gear add harness`): cuffs clip only to the waist rings, never to the collar
ring, the velcro rips open; `hd_blind` only after 3 verified harness tasks (`Task.after`); the harness's collar counts for collar tasks
(`IMPLIED`). Still never: anything that can pull on the neck, a gag with restraints, ice or timer releases.

**He does not live alone (owner, 2026-11-14; migration 070).** Every task message says: in your room with the door closed, quiet, nothing
left lying around or visible afterwards. "Someone's around (+2 h, once)" (was "Not alone right now") moves the photo deadline to 2 hours from the press, once per
task and never past free time; after that the task is done or it fails. No gag task; loud toys only in the alone version; the collar only inside a task.

## Brief texts, an extra task, training and exemptions (owner, 2026-11-15; migrations 077, 078)

- **Brief Chaster texts.** The voters see the task text, so it never starts with "Show:" and never mentions the code; the photo's privacy rule
  ("... only", "no face") stays. The DM explains the code. A training session's proof is a photo of the gym.
- **One extra task a day.** `python -m cli obedience-extra --owner-id <id> --at HH:MM --yes` files ONE extra erotic task for today (slot 1)
  beside the day's own task (slot 0); it runs the usual way once Chaster's task slot is free. `--anytime` is the owner's one-time exception:
  that task may start and run outside free time (quiet hours).
- **A wear exemption leaves a training session due** (it needs no cage): back before the end of the day's free time, he still does it, and its
  photo is read during the exemption too. Only when the exemption still holds as the deadline passes is it cancelled, quietly (no message)
  and without consequence. A training day inside an exemption is still planned and given at the start of free time (live, 2026-12-04: a
  24-hour exemption for a PE class covered his leg day and nothing planned it); no erotic task is planned or started during an exemption. A session cancelled
  that way before the fix can be counted on the owner's word: `python -m cli obedience-credit-training --owner-id <id> --date YYYY-MM-DD`.
  Claude's `training-credit` (D128, owner 2026-12-06) also counts one skipped for no free time or cancelled for plans, read from his workout
  app (`CLAUDE_CREDITABLE`, `review_status = 'claude_credit'`): never a missed one, it earns nothing, a credited session is no longer owed
  as a make-up, and each use goes to Claude's review.
- **A workout in place of the day's task (D130, owner 2026-12-06):** Claude's `training-today` turns today's task, while it is only planned
  or "Are you alone right now?" is unanswered, into an owed full session (`take_training_today(unanswered_ask=True)`, event
  `obedience.task_replaced`); a late tap on the old question gets "That question was withdrawn: today's task is your workout."
- **Clean-up heads-up** (owner, 2026-11-15): 30 minutes (`PREP_AHEAD`) before an erotic task (it may use a plug or a dildo; the task itself is
  chosen only at the alone question), a DM to use the toilet and rinse (plain lukewarm water, no soap; a douche not required). Once per task;
  none before a training session; never during an exemption (no task runs then).

## Surprise rewards (owner, 2026-11-15; research item a; migration 080)

About 1 in 5 verified obedience tasks (`SURPRISE_SHARE`) carries a surprise +0.05 (`SURPRISE_REWARD`), announced only in the "verified"
message. It is stored in `obedience_tasks.surprise` in the same transaction as the verdict and read by `get_surprise_rewards`; the daily
evaluation adds it to the day's bonus. Training and board tasks never draw one: they pay their own rewards.

## Brief Chaster texts, full DM (owner, 2026-11-15: "who doesn't use lube?")

`chaster_brief(text)` is what Chaster shows the voters: only what he does and what the photo shows, with short plug names. Lube, warm-up
and wearing-time sentences stay in the DM only. Training texts are brief already and go as they are.

## No heads-up without a lock (bug fix 2026-11-18, live)

The day after a release a clean-up heads-up came for a task that could never be put in Chaster (no lock). `_prep_notice` now waits while
there is no lock or the runtime halt holds, like the task itself; a task still waiting when free time ends is skipped without consequence.

## An unanswered alone question waits for no slot (bug fix 2026-12-17, live, D232)

An asked task with no answer yet returns before it looks at Chaster: it sends no "is waiting" notice and pushes no lines sheet aside.
The slot matters only once he answers; midnight still closes it (missed, or skipped when optional).

## Heads-up only before anal tasks; deadline = task time + 1 hour (owner, 2026-11-16; queue A0, A0b; migration 081)

At the clean-up heads-up (PREP_AHEAD before the task) both versions are chosen and kept in `obedience_tasks.prepared`; the answer to "Are you
alone?" picks one of them. The heads-up goes out only when a version goes in his ass (`uses_anal`: a plug, the Deep Diver, riding a dildo);
"may use" when only one does. The photo deadline is the task's own time (`task_minutes`: warm-up, holding and wearing times) + PHOTO_DEADLINE;
"Someone's around" adds the same. Discretion, safety and gear notes appear in full at most once a week (`reminders/`); a restraint task
always keeps "Key and shears within reach."


## Prostate training, sensory deprivation, waiting at the door (owner, 2026-11-15/16; autonomous queue B4-B6)

- `prostate_training` (alone only): the Deep Diver in, lying down, hands off the cage, 25 minutes. Doing the session counts; a hands-free
  orgasm is allowed and never counts as a release or touches tokens. Like every fixed task, at most once in REPEAT_DAYS (14), and never on a
  training day (that day's task is the session).
- Sensory deprivation: the `deaf` add-on ("AirPods in with noise cancellation on", gear `airpods`, owned by default) and the
  `sensory_kneel` tasks (blindfold or eyes closed). 15 minutes at most (`DEAF_MINUTES`), hands always free, never with cuffs behind the back
  or a gag.
- `door_wait` (needs the harness and a `leash`): kneeling at the door, the leash from the harness waist ring to the door handle, 10 minutes;
  the safety note says never the collar, a one-handed clip, shears within reach. Decided by Claude: not yet a release-task option (he owns
  neither piece); added when he does.

Leak audit (owner, 2026-11-16): for an additional wearer (`generic_names`) every piece is listed by its role (`ROLE`: vibrating plug, small
plug, suction-cup dildo...) and `gear add <piece> as <their name>` stores their own name (migration 088, `obedience_gear.label`); a picked
task's text has the owner's item names replaced by theirs (`personalize`, `NAME_VARIANTS`, toys only: restraints, the harness and the collar
keep their words because the safety notes are read from them). Without a label nothing changes, so the owner's texts are as before.

## `extra task` in DM (owner, 2026-11-16)

"I don't have a workout today, so I feel it's only right I have a proper erotic task." `extra task` or `extra task at 21:00` files ONE
extra erotic task for today (slot 1, `plan_extra_task`, the same row `python -m cli obedience-extra` files): the alone question, Chaster,
photo, vote and the usual consequences. Only when erotic tasks are on, no exemption or vacation, and the moment plus the photo hour fit in
free time (the owner's CLI `--anytime` exception stays CLI only). One a day.

**What Chaster's voters see (owner, 2026-11-16 23:35).** `chaster_brief` names the toys by what they are (the Deep Diver is a "vibrating plug",
the Bijou a "clear plug", the Gildo a "glass plug", the Rimfire a "large plug") and leaves out whether it vibrates; the DM keeps the full text.
A task photographed from behind adds a DM-only line on how (`PHOTO_HOW`: phone propped up on the self-timer, or one hand on the phone).

**An extra task is erotic (owner, 2026-11-16 22:40).** The extra erotic task (slot 1, `extra task`) drew "calf raises with the bar" as its
discreet version: `_pick(..., erotic_only=True)` never gives a workout to slot 1. A workout task's DM no longer says "do it in your room with
the door closed" (the gear is in the gym).

## The bot runs the Deep Diver (owner, 2026-11-17)

A task with the Deep Diver in has a button "It's in: run it": the bot then runs a session shaped for the task (warm-up, build, teasing,
finish; see `toy_control/README.md`) through Intiface Central on the PC, with a Stop button, and asks "How was that?" (Too weak / Right /
Too much) to set his level for next time. Without a reachable toy he gets a DM to run it himself as written.
A session is recorded (for "How was that?") only once the toy is reached (live, 2026-11-25). A task-board task runs the full pattern, since he starts it himself in free time and is never asked whether he is alone; a task with no time of its own runs `TOY_TASK_MINUTES` (the push-ups with the Deep Diver: 10 minutes, decided by Claude 2026-11-28) or 20 minutes.

**Pause and Continue (owner, 2026-11-23).** Next to Stop there is Pause: the toy goes off and the session's time waits; Continue goes on where
it stopped. The photo deadline moves by the time paused (also when a pause ends with Stop), never past midnight of the task's day
(`Ports.midnight`; event `obedience.task_deadline_moved`, reason `toy_paused`). Pauses are not limited: the time left still has to be done.

**Try again and `run toy` (live, 2026-11-23).** When the toy can't be reached, the message carries a Try again button (the first one is
gone after one press). `run toy` or `run toy 45` in the DM starts the session for his assigned Deep Diver task, like the button: the task's
own time, or the minutes he names, never more (he started a task himself while Intiface was closed and handed it to the bot later).


**Another wearer (2026-11-17):** `ObedienceTasks.custom` makes their erotic task come only from their own approved tasks (`custom_tasks/`), never this catalogue; with none that fits, `CUSTOM_FALLBACK`. The coach is told the short training session is optional.

**`task now` (owner, 2026-11-25).** "If the obedience task waits for me to answer, could we make it earlier": `task now` (or `úkol teď`)
brings today's task forward to now, only while it is still planned (before the question came), in free time with the photo hour inside it,
never during an exemption or a pause. The heads-up goes out at once on a plug day and the task follows on the next pass. Event
`obedience.task_brought_forward`. On days he doesn't send it, the random moment stays.


## "I have plans" (owner, 2026-11-29; D68)

`obedience:plans:<id>` ("I have plans (date, friends)") is never on the task card (owner, 2026-11-29: "It leads me to use it"); `plans_offer`
puts it under a reply only when he mentions plans (`is_plans_mention`, English and Czech) while today's task is open. Before the deadline only; a photo already sent stays in review.
The task closes as `cancelled` / `plans`, the Chaster task is taken back, nothing is raised and it never counts as avoided. An erotic task
comes back on his next day (`_carried`: alone only, once, within PLANS_CARRY_DAYS); a training session waits in the plan by itself.
`get_plans_days` is read by the daily evaluation (a paused day unless something else went wrong) and the weekly review (each use listed).
`correct_to_plans` turned 28 Nov's missed task into one, once (`system/plans_wiring.py`).


## Moved things name their day (D126, owner 2026-12-06: "Bot picks the day, names it")

Owner: "when I move a training because of plans, I want it to remind me the last day I can do it before I would get a not clean day and that
works for other things making that day not clean as well." The bot still picks the day (the next free one, D114); now it says which:
- "I have plans" on a full workout: the reply names the day it lands on (`TrainingPlan.next_makeup_day`, a forecast; free time and new plans
  can still move it); on an erotic task: it comes back once, on his next day without a workout when he is alone.
- A full workout an exemption ran out or that found no free time left: one DM, "couldn't happen (...): no consequence", with the day.
- On the make-up day, one reminder `MOVED_REMIND_BEFORE` (3 h) before its deadline, never in the first hour after it went out: missing it is
  a missed task, and an unexplained one makes the day not clean. Optional short sessions say nothing.

## No task on Tuesdays (D136, owner 2026-12-06)

"From now on Tuesdays no obedience tasks, because I wouldn't have time for that." `task_free_weekdays` (weekdays, Monday 0) stops `_plan`
on those days, so nothing is planned, asked or assigned. Per wearer since D151 (`schedule no task tue`, `schedule_settings/`): his Tuesday is seeded on his install; another wearer's set starts empty. With
his week from 7 Dec (D135) his erotic task days are Wednesday and Saturday; Monday and Thursday carry the optional short sessions and
an optional erotic task (D137), Friday and Sunday the full sessions.

D272: the same holds for a task Claude sets (`plan_claude_task` refuses a task-free weekday).

## Optional tasks on Monday and Thursday (D137, owner 2026-12-06)

"Now there aren't that many obedience tasks. I would add 2 optional ones: for Mondays and Thursdays." `_plan_optional` files one erotic
task in slot `OPTIONAL_SLOT` (3) on each of `optional_weekdays` (per wearer since D151, `schedule optional mon thu`; Monday and Thursday seeded on his install), at a random moment of
free time, beside the day's own task. Its question (`OPTIONAL_ASK`) says it is optional and adds a Skip button. Skip, or no answer by
midnight, closes it as `skipped` (`optional_declined` / `optional_not_taken`): no failure, no incident. Once he answers whether he is alone
it is binding like any task (his choice, "Binding once accepted"), and a verified one earns like the daily task ("Like a daily task").

## Task cards (inspection, 2026-12-07)

Live: a wardrobe board task came as "Your task for today" with "door closed ... Never numbing lube, never overnight", the leg day ended with
the lube line, and a verified board task was announced twice. Now the weekly full reminder (discretion and safety) goes on erotic tasks only
(an erotic board task is `board:e:...`; a chore or workout never uses it up), training cards and workouts keep only the stop line
(`STOP_LINE`), a board task is called "Your board task", and a verified board task is announced once, by the board.

## Gear in conversation (D165)

`system/gear_talk.py` `GearTalk`, for the owner and every other wearer: "I have a collar" gets the question "Do you want me to add a collar to your gear?" below the
ordinary reply, "my blindfold broke" the one about taking it off. `mentioned` finds the pieces (`_WORDS`), the local model answers OWNS, GONE or NONE for each, and only
a yes (button or typed) runs the same `gear add` / `gear remove` as before, with their rules (a lost or broken piece goes at once). Without a model only plain wordings
count. The owner's gym is never gear. The model is told that the app asks, so its reply does not.

## While they are alone, and not a minute longer (D163)

For a wearer who said when they are alone (`Ports.only_alone`, `Ports.alone_until`):

- a weekly pattern settles every day: on a weekday they did not name, no daily task comes;
- the task must fit: its own minutes, 5 to start and `CLEAR_UP` (10) to dress and put everything away before the hours end. The deadline never lies later, and
  the card says by when to be dressed. Answered with less than `LEAST_ROOM` (25) minutes left, there is no task and no consequence;
- "Not alone", "Someone's around" or words such as "my sister just got home" take the task off with no consequence, also when it is out already. It is asked again
  at least `ASK_AGAIN` (90 minutes) later, only while the hours last. Nothing erotic is ever asked with somebody home.

## Without photos (D162)

Table `task_photos` (migration 122, written by `set_task_photos`): no row or 1 = a photo and the community vote, 0 = neither. `ObedienceTasks.photos`
reads it at every step for another wearer; the owner's tasks always need one. Without photos:

- the Chaster task is assigned with `verificationRequired` and `codeRequired` off, and `without_photo` drops the "Photo ..." sentence;
- the card has a Done button (`obedience:done`); "done" in the chat or the task completed in Chaster means the same;
- the task closes as passed / verified with `review_status = his_word`. The event carries `his_word`, so it raises routine Trust but not Honesty;
- missed, late or abandoned in Chaster has the usual consequence. (Abandoned counts for tasks with a photo too; before, it passed after a while.)

The same switch turns off spot checks, the relock picture and recovery chores, and lines are typed instead of written on paper.

## Only while they are alone (D161)

`Ports.task_time` (another wearer): the moments a daily erotic task may come, from `schedule alone`. `replan_today` moves a task that is only planned when
those hours change; `stop_today` ends the open ones after a safeword, with no consequence. None (the owner): free time, as before.

## Naming a task (D191)

`naming.task_name(row)` says a task in a few plain words ("your Lower body A workout"). The reply to a task asked for while one is out names it with its
deadline, the question "is that what you mean?" names it, and a training session done on the wearer's word is named and asks what they managed.

D228 (owner, 2026-12-17): a wearer whose tasks come only while alone, answering "not alone" with no time alone left that day, gets a short
non-erotic body-weight task (`NOT_ALONE_TASKS`, never yesterday's) at once instead of none; it counts as usual. With time alone left, the
task is still asked about again later; a task already out that is interrupted still just comes off.

D231 (owner, 2026-12-17): the alone question also offers "Alone, but busy" (owner's install; not on optional or only-alone days): a task to wear
while doing other things (`BACKGROUND_KEYS`), with his gear and not a recent one, else the full version. Mandatory like the others.
