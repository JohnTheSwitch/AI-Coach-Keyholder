# supervision — Proactive supervision state (v0.39 Phase 1)

Canonical: `docs/architecture/v039_adaptive_release_and_supervision_proposal.md`
(final, section 11). Phase 1 is the **state and the Trust levels only**; check-in
prompts, answers, evaluation and penalties are later phases.

- **State** (`repository.py`, migration 028 `supervision_states`): since 2026-11-13 (owner) it follows **short-term Trust**, see
  "Short-term Trust" below. Emits `supervision.entered|exited` (domain id only). Consumer registered when `ENABLE_SUPERVISION=true`.
- **Trust levels** (`models.py`, pure): Level 4 `0.85–1.00` (0 check-ins/day,
  hygiene every calendar day), Level 3 `0.70–0.84` (1, every 2 days), Level 2
  `0.45–0.69` (2, every 3 days), Level 1 `0.00–0.44` (3, every 4 days). Hygiene
  availability is by **calendar day in `APP_TIMEZONE`**, not rolling hours.
- **Decision (owner):** check-ins apply whenever the Trust level is below Level 4 (score < 0.85); the < 0.40 threshold
  only switches on the strict *Supervision Mode*. Cadence is therefore level-based: Level 3 one per day, Level 2 two,
  Level 1 three.
- **Owner, 2026-11-16:** while in Supervision Mode, 3 check-ins a day (Level 1 cadence) regardless of the level; the quiet time after
  an answer is 90 minutes then instead of 3 hours (decided by Claude, so the third is not silently skipped). When supervision ends, the extra
  unsent slot of the day is skipped.
- Isolation: imports nothing from `chaster*`, `conversation_engine`, `application`,
  `bot`, `discord` or `ai`.

## Phase J3: the coach and check-ins

`CheckInService.prompt_suffix` (set by the bot when `ENABLE_COACH` is on) adds today's commitment and an invitation to a scheduled question. It is plain code, so
the periodic cycle gains no model call, and a failure leaves the plain question. The release check-in keeps the owner's wording. A reply to a check-in becomes a
coach turn with the negotiation instruction (`system/coach_dm.py`), and with `ENABLE_COACHING_MEMORY` on a filtered, dated copy goes to Coaching Memory. The check-in
user now falls back to `OWNER_USER_ID`, like the coach. `mentions_safety_issue` no longer matches "number" (`numb\w*` was too broad).

## Phase 2: proactive check-ins (migration 029, `ENABLE_CHECK_INS`, default on)

`checkins.py` (service), `checkin_schedule.py` (pure slot placement), `checkin_evaluator.py` (rubric).
- **Scheduling:** each local day, `n` check-ins by level, placed only in the discretionary window (never quiet or work
  hours), one random instant per part of the window (a single check-in uses the later half); idempotent per
  (user, date, slot); unsent slots are skipped if the level improves.
- **Delivery (at-most-once):** claim (`sending`) before the send; `DiscordCheckInSender` in `bot/` hands the DM to the
  Discord loop. Undeliverable (DMs closed, not ready, no Discord id) and skipped (late, or the window closed) are never a
  miss; an ambiguous send or a crash is `needs_review`, never resent. One open check-in at a time.
- **Replies:** `ApplicationService` forwards a free-text message (not a command, not a Chaster status question) through an
  injected callable. A reply within the 60-minute deadline is stored locally (never in an event payload) and merged if
  several arrive.
- **Rubric (versioned, `RUBRIC_VERSION = "1"`):** the model only classifies: `SUFFICIENT | INSUFFICIENT | UNCERTAIN |
  NOT_EVALUATED`. Pain/injury/medical/emergency words (English and Czech) are `UNCERTAIN` without calling the model.
  `UNCERTAIN`, `NOT_EVALUATED`, malformed output or a model failure never carry a consequence.
- **Consequences:** silence past the deadline -> `missed` -> event `check_in.missed`; `INSUFFICIENT` -> a 30-minute
  follow-up window (a sufficient follow-up clears it); still not sufficient -> `check_in.insufficient`. The Trust Manager
  records `CHECKIN_MISSED` / `CHECKIN_INSUFFICIENT` evidence (owner matrix: 1st miss -0.02, 2nd consecutive -0.04, 3rd and later
  -0.06, insufficient -0.01; the position is carried as `streak` in the `check_in.missed` event),
  idempotent, with an immediate recalculation. A missed check-in never vetoes a release.
- **Strict Supervision Mode (Trust < 0.40, owner rule):** owner, 2026-11-13: the response deadline stays 60 minutes (it dropped to 30, and misses
  from being busy deepened the supervision that answering ends; `CHECKIN_STRICT_RESPONSE_TIMEOUT_MINUTES` is no longer used). Check-ins are placed
  so the whole time to answer ends before quiet hours (`slots_for_day(answer_window=...)`), and the rubric classifier runs deterministically
  (temperature 0, fixed seed), like the judges. The
  follow-up window after an `INSUFFICIENT` answer from 30 to 15 minutes (`SupervisionService.is_active(domain)` is read when the
  prompt is sent / the verdict arrives; stored per check-in). Env: `CHECKIN_RESPONSE_TIMEOUT_MINUTES` (60),
  `CHECKIN_FOLLOW_UP_MINUTES` (30), `CHECKIN_STRICT_RESPONSE_TIMEOUT_MINUTES` (30), `CHECKIN_STRICT_FOLLOW_UP_MINUTES` (15).
- **Escalation (`escalation.py`, migration 030):** three CONSECUTIVE missed check-ins, or three missed within any rolling 48 hours,
  register one low-severity Incident (rule group `CHECKIN_REPEATED_NONCOMPLIANCE`: low impact, partial breach, severity `minor`)
  through the Trust Manager and confirm it as `system_verified`; the Penalty Engine then consumes it like any confirmed Incident.
  Only concluded check-ins count; skipped, undeliverable and needs_review prompts are ignored (neither a miss nor a streak
  breaker). Misses up to an escalation are covered and never counted again; the ledger is
  `UNIQUE` per triggering check-in and a crash between register and confirm is finished on the next pass.
- Config: `CHECK_IN_TRUST_DOMAIN` (default `routine`; sets the level and receives the evidence), `CHECK_IN_USER_ID`
  (defaults to `CHASTER_EXECUTION_WEARER_USER_ID`).

Phase J2: check-in escalation no longer confirms anything. Three missed check-ins lower Trust (per-miss evidence) and issue a Warning (event
`check_in.warning_issued`, DM, retried until delivered); the Incident stays UNCONFIRMED until the keyholder runs
`python -m cli check-in-escalations confirm|dismiss <incident id> --owner-id <id> --yes`.

Phase J2: `open_release_check_in()` opens the on-demand check-in of the Communication-First release (`RELEASE_SLOT`, once per local day). A reply
counts whatever its verdict, and left unanswered it expires as `skipped`, never `missed`. See `release_engine/README.md`.

## Photo check-ins (owner, 2026-11-13; migration 053, `photo_check_ins.py`)

Some check-ins ask for a verification picture in Chaster instead of a text answer: a text answer only shows the wearer was at their phone, a
picture with Chaster's code shows the lock is on.

- **Consent:** only after the wearer sends `photo check-ins on`; `photo check-ins off` stops them at any time and closes an open one as
  `skipped` (never a miss). Stored in `photo_check_in_consent`; events `supervision.photo_check_ins_consented` / `_revoked`.
- **How often:** per week by Trust level (`PHOTO_CHECK_INS_PER_WEEK`): level 4: 1, level 3: 2, level 2: 3, level 1: 4. Each local day is drawn
  once (`last_drawn_date`, so a restart never redraws), the week's remainder spread over its remaining days; a skipped one (PC off at its time)
  does not count and can come back later in the week. Level 4 gets photo check-ins although it gets no text ones.
- **When:** slot `PHOTO_SLOT` (50), inside the discretionary window, with the whole `PHOTO_RESPONSE_TIMEOUT` (2 hours) inside it too. A photo
  check-in neither waits for nor holds back a text one; a text reply never answers it.
- **The answer:** the bot reads only the submission times of the verification pictures on the connected account's locked locks
  (`PeerReviewReader.picture_times`, every 5 minutes while one is open). A picture between the prompt and the deadline (2 minutes of clock skew
  allowed) answers it, and the wearer gets "Got your verification picture". None by the deadline is `missed`, with the same `check_in.missed`
  event and consequence as a text check-in (Trust and warnings only). Pictures that cannot be read are never a miss: `skipped` after 2 more hours.
- The picture itself, its code and its review stay on Chaster; a rejection goes through the community review watch as before.

## Leaving Supervision Mode (owner, 2026-11-13; migration 056)

Live, routine Trust sat at 0.00, and leaving needed 0.50 twice: only clean days earned anything (+0.008 at first), so about 24 perfect days in a
row, and one miss started it over.

- **A good check-in earns Trust:** a scheduled or photo check-in answered on time and well enough emits `check_in.answered`, recorded as
  `checkin_answered` evidence of **+0.02** (as much as a first miss costs). The release check-in never earns; `answered_uncertain` neither.
- **Hygiene:** hygiene Trust had no way up. A planned opening relocked on time emits `hygiene_opening.relocked_on_time` (exemptions), recorded as
  `hygiene_on_time` evidence of **+0.02**. A health opening or a late relock earns nothing.
- **A task verified in Chaster** (owner, 2026-11-17): an obedience, training or board task the community verified is `task_verified`
  evidence of **+0.02** in the check-in domain, like an answered check-in (`obedience.task_decided` -> trust_manager). Not backfilled; an
  owner credit (`obedience-credit-training`) earns nothing.
- The probation (7 clean days) and quiet-days (14 days, hygiene) exits built first that day were replaced the same day by short-term Trust,
  which gives the same timings from one rule. Their columns (`probation_days`, `probation_since`, `probation_proofs`, migration 056) and
  `recovery_streak` stay and are no longer used.

## Short-term Trust (owner, 2026-11-13)

One Trust score had two jobs: what the system allows (slow, right for privileges) and "is it going badly right now?" (Supervision Mode). With
one number, a bad week took weeks to climb out of. Now:

- **Long-term Trust** is the score in `trust_domain_state`, unchanged. It sets the hygiene allowance, the Penalty Window length, the token pool's
  Trust part and the **check-in level** (check-ins per day). The level stays long-term on purpose: check-ins produce the short-term evidence, and
  tying their number to it would switch them off after one good week, leave short-term Trust without evidence and switch them back on.
- **Short-term Trust** (`trust_manager/short_term.py`) is the share of good evidence among all evidence of the domain in a rolling window:
  `good / (good + bad)`, with effective weights (raw x confidence, capped). `clean_streak_bonus` is left out (it repeats the check-ins), and so are commitment reports (`commitment_kept`, `commitment_not_kept`): nothing checks them, so supervision is decided only on what the system observed. No
  evidence: unknown. The window is **7 days** for the check-in domain (`CHECK_IN_DOMAIN_WINDOW`) and **14 days** for any other (hygiene).
- **Supervision Mode** follows short-term Trust only (`supervision/models.py::decide`): it starts below **0.40** from at least **5** pieces, ends at
  **0.60** or above (any number of pieces), and the band between changes nothing. Unknown changes nothing, so a domain with no evidence at all
  stays as it is. Evaluated on each `trust_domain.recalculated` and on each `daily_evaluation.completed` (all domains), so evidence ageing out
  of the window ends it without a new event. A domain no longer tracked (deactivated) ends it, or it would hold every release for good.
- **Only a new bad piece starts it** (D209, owner 2026-12-15): it enters only if the record was already below 0.40 (5+ pieces) when the newest bad
  piece arrived, and that piece came after the last supervision ended. Good evidence ageing out of the window, or a good piece making up the
  fifth, never starts it (live: hygiene started on 15 Dec and honesty on 13 Dec that way). `cli supervision-end` ends a running one.
- **A withdrawn incident takes it along** (D236, owner 2026-12-18): when an incident is withdrawn, the rule above is checked again without it
  (a reversed piece is no bad piece); if no other bad piece after the last exit would have started the running supervision, it ends.
- In practice: every check-in answered for about six days ends routine supervision after a bad week (`TestTheLiveHistory` replays the owner's
  November record), answering two of three keeps it off, one of three starts it. Two on-time hygiene openings outweigh a minor hygiene incident.
- What supervision does is unchanged: it holds releases and shortens the follow-up window after an insufficient check-in answer.
- Owner reads: `TrustManager.get_short_term_trust()`, `SupervisionService.get_short_term()`. The wearer never sees either score.

## No check-ins while unlocked (owner, 2026-11-18)

The composition passes `paused(now)` = a vacation OR `OwnerLockResolver.known_unlocked(now)` (a lock search succeeded and found no lock of
his). Then, as in a vacation, nothing is scheduled or sent and open check-ins are `skipped`, never missed. A failed search or a fresh start is
never "unlocked". The daily evaluation records a day as paused when the lock had ended before it and nothing locked was read during it
(`system.keyholder_lock_source.get_unlocked_throughout`). Tenants are unchanged.

## The morning report (owner, 2026-11-15; roadmap "Approved, not built yet" item 5, protocol rung 1)

A check-in row in slot `MORNING_SLOT` (90), switched on by the bot (`morning_on`). Planned once quiet hours are over; due by 12:00 on a workday
(or the wearer's own time, D271: `py -m cli morning-due`) and 13:00 on a weekend or public holiday, or 2 hours after the bot came back that morning (`online_since`), whichever is later. The bot **asks
by itself** at a random moment between 08:00 and 10:00 local (`MORNING_ASK_FROM`, fixed per report from its id; a bot that was off then asks
when it comes back), or earlier on his first message of the day (that message is not the report). Owner, 2026-11-18: until then it was asked
only on his first message, which he never asked for. What he sends after the question is the report: any content, no model (`answered`,
which earns Trust like any answered check-in). An asked report with nothing by its time is a **missed check-in** (`check_in.missed`, with the
usual streak and escalation); one never asked is `skipped`, never a miss. An older miss whose question was never sent is voided at the next
pass (`skipped` + `check_in.voided`; the Trust module adds a correction with the opposite weight, `_void_check_in_evidence_in_transaction`). Suspended during a wear exemption or the runtime halt (`morning_suspended`: then `skipped`, never a miss); a vacation
pauses it with every other check-in. Ordinary check-ins wait while it is open (one open text check-in at a time).

## Fixes and reads of 2026-11-16 (owner)

- **A corrected check-in nets out** in short-term Trust (`trust_manager/short_term._net_corrections`): an owner correction (`manual_review`,
  same source entity) used to count as a separate good piece while the miss still counted as bad.
- **A thin answer is announced:** `insufficient_pending` queues "That answer is too thin for me to count it. Add a sentence or two within
  N minutes..." at once; before, the follow-up window was invisible.
- **Reads for "what holds my release"** (`system/release_status.py`, Proposal A): `get_active_domains()` and `get_estimated_end()` (about
  when short-term Trust would reach 0.60 if every check-in is answered; a rough guide, never shown as a score).

## The test lock does not count (owner, 2026-11-17)

Check-ins missed or answered too thinly before Fri 13 Nov 00:00 Prague (`supervision.models.SERIOUS_FROM`, while the lock was still a test)
are left out of short-term Trust (`misses_from` in `trust_manager/short_term.py`, passed by `system/composition.py`). They stay in the
record and in long-term Trust; incidents from that time still count. Raised 2026-11-16 10:50, held 24 hours (cooling-off), confirmed.


## Supervision: one photo a day, and a notice (D124, owner 2026-12-06)

Owner: "I think better suited are the photo check-ins" (chose "1 photo a day"). In Supervision Mode of the check-in domain, with photo check-ins
on (`CheckInService.photos_on`), the day gets no text check-ins and exactly one photo check-in (`_schedule_supervision_photo`: a random time
whose whole answer time is in the discretionary window; a day already drawn without one still gets it; never a second). Unsent text check-ins
of that day are skipped, never missed. Without photo consent supervision keeps the three text check-ins (no photo demands without consent).
A photo answered while in supervision carries `supervision_photo` on `check_in.answered` and earns `SUPERVISION_PHOTO_WEIGHT` (+0.04, "a picture
proves more than a text reply"); the release-status estimate then counts one photo a day at that weight.

Owner: "I didn't know I was in a supervision" (chose "Yes, both"): `system/supervision_notice.py` consumes `supervision.entered|exited` and
queues one DM each (what changes, that it holds the release, what ends it; never a score). Wired for the owner and for each tenant.

## A wearer's own check-in hours (D187)

`check_in_window.py` owns `check_in_windows` (migration 127): local hours in which the wearer's regular check-ins go out, set by Claude with
`python -m cli check-in-window --tenant <id> --from HH:MM --to HH:MM --reason ... --yes` (or `--clear`). `slots_for_day(own=...)` plans inside them, also in work
time, and never lets the answer run into quiet hours; a check-in already planned outside them is moved. `excuse_missed_check_in` (`python -m cli
check-in-excuse`) turns a missed check-in into `skipped` with `check_in.voided`: Trust takes the miss back, and the daily evaluation looks at its day again.

D218 (owner, 2026-12-17): another wearer can have their own time to answer a check-in (`wearer_locale.check_in_answer_minutes`, migration
132, 30 minutes to 12 hours), set by the owner with `py -m cli check-in-time --owner-id ... --tenant ... --minutes 180 --yes`; it replaces
`CHECKIN_RESPONSE_TIMEOUT_MINUTES` in that wearer's settings from the bot's next start.
