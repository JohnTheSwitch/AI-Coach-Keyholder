# release_engine — Single Barrier release, domain core (v0.39 Phase 1)

Canonical: `docs/architecture/v039_adaptive_release_and_supervision_proposal.md`
(final, section 11) and `activity_authorization_technical_design.md` (ledger shape,
`commit_authorization`). **The domain core never calls Chaster itself.** `system/release_tick.py` (`ReleaseEnginePeriodicTask`) drives it from
the periodic cycle behind `ENABLE_RELEASE_ENGINE`; the barrier is lowered through `chaster_execution`. No model, Discord or conversation path can reach it
(AST-guarded; nothing in `conversation_engine`, `application`, `bot`, `chaster*`,
`ai`, `memory_system` or `rules_engine` may import it).

## What exists

- **Token ledger** (`ledger.py`, migration 027): append-only `token_ledger`
  (`earn | spend | adjustment | reversal`), balance = `SUM(delta)`, no update/delete
  path, one SPEND per authorization (partial unique index), one REVERSAL per entry,
  one EARN per source event. Tokens are a hidden mechanism: nothing here is exposed.
- **Scheduler** (`scheduler.py`, pure): target = `WORKDAY_END` (local) + an offset of
  `UNLOCK_WINDOW_MIN_OFFSET_MINUTES`..`MAX` (30–210) drawn by HMAC-SHA256 from a
  stored secret seed and the local date. Deterministic per (seed, date), so a plan
  survives a restart without redrawing; a different date gives an independent draw
  (used for re-targeting). The result is always checked against the window
  classifier; configuration is rejected if `WORKDAY_END + max offset` would reach quiet
  hours. Weekends and holidays use the same base time (see the proposal, section 11).
  **Same day (owner, 2026-11-17):** when today's moment has already passed or is not free time, a new secret moment is drawn from the
  free time left today (5-minute steps, HMAC of the seed and the date); only with no free time left does the release move to a later
  day. `ReleaseEngine.same_day()` (called by the tick) applies this to a plan made before the rule: earned today, targeted for a later
  day, and free time left today -> retargeted to later today.
- **`ReleaseEngine`** (`service.py`):
  - `ensure_plan()` — requirement met (balance ≥ 1) never unlocks immediately; it
    stores one `planned` plan (secret `target_at` + `seed`) per user.
  - `commit_authorization()` — the commit point (D8). In one transaction: due? →
    hard vetoes (penalty window, supervision cancel the plan) →
    lock barrier confirmed (else retry later) → window must be DISCRETIONARY (else
    re-target) → binding balance re-check → SPEND exactly one token → `authorized`.
  - `commit_backstop()` — `MAX_BARRIER_HOLD_HOURS` safety release: no token, ignores
    token/veto gates, still needs a confirmed barrier and a valid window.
  - Provider progress: `authorized → provider_requested → provider_confirmed |
    provider_failed | physical_state_unknown`. A provably failed request reverses the
    spend (compensating row); an unknown outcome keeps it and needs a human.
- Events carry ids only (`release_plan.created|retargeted|cancelled`,
  `release.authorized|provider_requested|provider_confirmed|provider_failed|
  physical_state_unknown`); never a timestamp, target or seed.

## Phase 2: the periodic tick (`system/release_tick.py`)
One pass per cycle: sync provider states from the execution plane -> stop if a release is in flight -> hard
vetoes (penalty window, supervision) cancel any plan -> requirement met (balance >= 1) and the
barrier confirmed up -> ensure the secret plan -> plan due -> `commit_authorization()` (spends the token) and record an
`UNFREEZE` decision under rule `barrier.release` -> backstop when the barrier has been up `MAX_BARRIER_HOLD_HOURS`
(72, placeholder; ignores vetoes, spends nothing, still needs a valid window and a confirmed barrier).
  **Only for a broken release check** (owner, 2026-11-17, option A: "it just seems like a gap"): it fires only after every tick has failed
  for `MAX_BARRIER_HOLD_HOURS` in a row (`ReleaseEnginePeriodicTask.release_check_broken`). Not earning a release, supervision, a penalty
  window or debt never reach it, and a gap with no ticks (the bot off, the PC asleep) is not a failure. The emergency unlock, `halt` /
  `leave` and Chaster's own limits stay the safety outside this software.
  Live, 2026-11-13: the stored lock reading predated the system's own refreeze ("not frozen"), nothing refreshed it while supervision held
  releases, and the backstop pre-checked that reading, so it could never fire. The backstop now refreshes the reading itself whenever it is
  older than 6 hours (`_BACKSTOP_RECHECK`), retrying a failed refresh at most hourly.
- **The owner's lock, recognised** (owner, 2026-11-13; `system/owner_lock.py`): `RELEASE_LOCK_ID`, `PENALTY_FREEZE_LOCK_ID` and
  `EXEMPTION_LOCK_ID` may be `auto`, with `OWNER_CHASTER_ACCOUNT_ID` set to the owner's own Chaster account id. The owner joins the keyholder
  account's premade shared lock; the system takes the newest active non-test lock the keyholder holds that the owner wears (searched at most
  every 10 minutes, read-only). A lock worn by anyone else is never acted on and the owner is told; none means nothing acts. Fixed ids still work.
- **The first sighting of a lock** (owner, 2026-11-13; migration 060 `release_lock_first_seen`): every 10 minutes the tick looks at the
  recognised lock; the first time a locked keyholder lock is seen and it is not frozen, a FREEZE decision is recorded (`barrier.freeze`,
  trigger `barrier-first:<lock id>`). Once per lock: a lock seen frozen is only recorded, and a lock a release unfroze is never frozen by this
  rule (the release session's refreeze handles that). It waits while execution is off or halted, so the first freeze is not lost.
  The other way round, the refreeze never acts on a lock first seen after the release it belongs to: that lock is not the one the release
  lowered (live, 2026-11-23: a new lock was frozen twice, a minute apart, from the reading taken before the first freeze).
- **The owner's test release** (owner, 2026-11-13; migration 057 `release_owner_requests`): `python -m cli release-test-override --owner-id <id>
  --yes` files ONE request; the running bot's tick carries it out with `commit_owner_test()`: spends exactly one token (`owner_test_release`)
  and releases despite supervision or a penalty window, but only with a confirmed barrier, in the free-time window, with execution on and the
  halt clear. No token refuses it; an unused request expires after 6 hours (`OWNER_TEST_VALIDITY`). The usual refreeze follows the session.
- **Never spends for a release that cannot happen:** nothing is committed unless the execution plane is active and the
  runtime halt is clear (planning-only otherwise). A decision that will never execute (older than ~16 minutes) is undone:
  the spend is reversed.
- **Provider mapping:** decision `executing` -> `provider_requested`; `executed` -> `provider_confirmed`;
  `failed`/`blocked`/`expired` -> `provider_failed` (refund); `needs_review` -> `physical_state_unknown` (spend kept,
  human review, no new plan while open).
- **Chaster reads are minimal:** the observation is refreshed (read-only) at most once per 15 minutes and only when a
  decision depends on it. Raising the barrier (`FREEZE`) is NOT automated: it stays a manual / Chaster-side act.
- **Model-facing:** `ReleaseEngine.coarse_phase()` returns only `requirements_met_pending` / `requirements_not_met`; the
  composition root hands it to the prompt through `ReleasePhaseContextProvider` (guardrail rule 6 forbids any timing).
- Weekends and public holidays use a 10:00 base (`WEEKEND_RELEASE_START`) + the same 30-210 minute offset.

## Release lock read as its keyholder (`RELEASE_LOCK_ID`, owner 2026-11-10)
Without a wearer connection the tick had nothing to observe, so it never ran. With `RELEASE_LOCK_ID` set, `system/keyholder_lock_source.py` reads that one
lock with the keyholder connection (`GET /locks/{id}`) and hands it on only when the connected account's role is `keyholder` and it is `locked`. The
release belongs to `CHASTER_EXECUTION_WEARER_USER_ID`, else `CHECK_IN_USER_ID`, else `OWNER_USER_ID`. Everything after the observation is unchanged.

## The release log (`logs/release.log`, owner 2026-11-10)
The owner wants every release decision readable from the files, the release time included. `ensure_plan` writes the planned unfreeze time,
`commit_authorization` and `commit_backstop` write every outcome except "not due" with the gates behind it, and the tick writes each change of its
outcome once (not every minute) with the facts: token balance, plan, halt, execution, penalty window, supervision and the last lock reading. A plan
that is due while the halt is on or execution is off now says so (`plan_due_but_halted`, `plan_due_but_execution_off`), and so does a token held back by a veto (`release_held:supervision_active`, `release_held:penalty_window_active`; live 2026-11-12: two days without a line). The time goes only to the
log file, never into an event payload, a message or a model, which still see no time (`infrastructure/decision_log.py`).

## Phase 3: token earning and the re-freeze
- **Earning (owner rule, superseding the per-goal token):** tokens come EXCLUSIVELY from the daily Token Progress Pool
  (`token_pool.py`, evaluated at local midnight by `system/daily_evaluation.py`): `P_daily = (0.75 * goals_met/goals_assigned
  + 0.25 * Trust) * 0.286`. Owner, 2026-11-13: a day without goals uses the share of check-ins answered as its goal ratio (1.0 only when
  nothing was due either), and a day with a confirmed incident in any domain adds nothing (before, the pool filled on bad days too, about one
  token every five days at Trust 0.00 with every check-in missed). Each full 1.0 earns one token
  (`token_pool.earned`, idempotent per date) and is subtracted. A completed goal earns nothing by itself.
- **Release session:** the discretionary window in which the provider confirmed a release (`last_confirmed_release()`,
  `release_session_over()`). It ends when quiet or workday hours begin or the local date changes (this is also the daily
  session expiry). While it lasts the token balance is naturally 0 (the token paid for this release), so the balance rule below
  applies only outside a session.
- **Re-freeze (`system/release_tick.py`, `barrier.freeze`):** once the session is over and a fresh observation shows a locked
  keyholder lock that is NOT frozen, one `FREEZE` decision is recorded per release (reason code: window ended / no token).
  It only ever re-raises a barrier this system lowered (a lock that was never released by the engine is left alone), is not done
  while a release is in flight, needs execution to be active and the runtime halt clear, and is retried up to 3 times with a
  30-minute back-off after a blocked / failed / expired attempt. `needs_review` is never retried.
- **Limits:** the barrier pool (2 per 24 h, 4 h cooldown) counts RELEASES (unfreezes). A re-freeze is never blocked and does not
  use the release budget, otherwise a release and its re-freeze would block the next day's release.

## v0.39 Phase F4: Progressive Conditioning (`conditioning.py`, migration 038, `ENABLE_SLAVE_TRAINING`)

The pool pays a token at `base(mode) * factor` (base 1.0 Standard, 2.0 Advanced). The hidden factor (1.000 .. 1.500, +0.025) rises only through the consumer of
`release.provider_confirmed` for a `token` authorization, with the owner's per-database switch on and the wearer's `conditioning` on (off freezes it). Never in events,
logs, prompts or wearer replies. See docs/architecture/phase_f_proposal.md section 9.

## Phase J2: Communication-First release (`system/release_notice.py`, migration 045)

A missed check-in is no veto. When every release condition is met, and only then (the plan's timing stays secret), the user is told they are
eligible before anything else happens. If today's check-in is incomplete, that same message requests it and the release waits; the reply releases
them on the next cycle (at most `CHASTER_EXECUTION_INTERVAL_SECONDS`), whatever a rubric makes of it. No token is spent while waiting. An unanswered
prompt expires as `skipped` with no Trust effect; an undeliverable prompt never holds a release; a window that closes meanwhile is explained once.
The backstop never passes through this.

## The age of the lock reading in release.log (2026-11-12)

Live, every "release_held" line carried a 42-hour-old reading ("lock_frozen": false) that read like the lock's current state. The decisions
themselves refresh the reading when they need it and treat an old one as unknown; the log line now adds `lock_reading_age_hours` and, past
`LOCK_DATA_MAX_AGE`, `"lock_reading": "stale: ..."`.

**Pool bonus (owner, 2026-11-15).** `apply_day(..., bonus=)` adds a non-negative bonus to an earning day's progress; used for verified training sessions (+0.15 full, +0.08 short). A day with a confirmed incident still adds nothing.

**Harder (owner, 2026-11-15).** Base thresholds are now 1.5 (standard) and 3.0 (advanced), the factor rises by 0.05 per confirmed token release up to 2.0 (20 releases, as before). Without training that is about 5.2 -> 10.5 days per token in standard and 10.5 -> 21 in advanced at full performance; verified training cuts it by about a third. The owner switch for tenant_0 was turned on the same day. The research export bands the factor only up to 1.50 (its contract with the receiver); a higher factor is left out of the export.


## Partner releases (owner, 2026-11-29; D69)

`partner.py`: a SPEND of 1 (2 during a Penalty Window), `reason_code` `partner_release`, allowed while the balance stays at or above minus the
cost (one advance). Every check elsewhere is `balance >= TOKEN_COST`, so a negative balance simply waits for earned tokens; `release_status`
says the advance is paid back first.

## A workout pair per token (D273, owner 2026-12-22; `token_workouts.py`, migration 145)

Waiting since 2026-12-29 for the owner's next lock and for no health break to run (D318, `TOKEN_WORKOUT_REARM` in `system/composition.py`). In force: every token on his install needs one verified full upper-body and one verified full leg workout since the last token. The pool keeps
filling meanwhile, and one pair pays one token. In force only from the relock after the first release confirmed after the rule was armed
(`token_workout_rule`). The numbers and limits are the constants in the module; `system/daily_evaluation.py` applies them. The pair is waived while
health has kept the wearer from full workouts for 7 days, and once the points have been ready for 28 days.
