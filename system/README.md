# system — Composition Layer

The runtime/bootstrap layer `system_state_machine.md` Section 7 and
Finding 4 describe: owns startup sequencing and cross-module event
wiring, no domain state of its own, no business decisions
(`philosophy.md` 2.11 applied to orchestration itself).

## What this delivers (Phase 2.4-2.6)

- **`infrastructure/consumer_registry.py`** — the Consumer Framework:
  `ConsumerRegistry` (event_type → handler(s) mapping) and
  `process_pending_events()` (claim → dispatch → mark published, tying
  together `infrastructure/outbox.py`'s existing primitives with the one
  piece that was missing).
- **`infrastructure/startup_lease.py`** — `acquire_system_startup_lease()`/
  `release_system_startup_lease()`, the restart-safe DB lease
  (LEASE-1) guaranteeing at most one process instance performs startup
  reconciliation at a time.
- **`system/startup.py`** — `on_system_startup()`, calling, in order:
  1. `TrustManager.recover_trust_manager_state()`
  2. `PenaltyEngine.recover_penalty_window_state()`
  3. `RecoveryPlanManager.recover_recovery_plan_state()` (Phase 2.6 —
     a consistency check, depends only on step 2)
  4. `process_pending_events()` (the outbox publisher, last, so events
     from steps 1-3 are delivered immediately)

  Steps 3-5 of `system_state_machine.md`'s full sequence (Activity
  Authorization, Hygiene Privilege, Goal Management) are not called —
  those modules do not exist yet. No placeholder calls were added for
  them.
- **The first real, working cross-module event subscription** —
  `build_consumer_registry()` wires Penalty Engine to react to Trust
  Manager's `incident.confirmation_changed` (filtered to
  `new_confirmation=CONFIRMED`), replacing what was previously only
  directly-callable via `PenaltyEngine.start_window_if_eligible()`.
- **A second, independent consumer wiring (Phase 2.6)** — Recovery Plan
  reacts to all five of Penalty Engine's own `penalty_window.*`
  lifecycle events, the same consumer-handler discipline applied a
  second time by a different pair of modules. See
  `recovery_plan/README.md` for a real cascading-events finding this
  integration surfaced and how it was fixed
  (`infrastructure/consumer_registry.py`'s `process_pending_events()`
  now drains a full event cascade within one call, not just the first
  event).

## A real architectural finding, not merely a plan followed

Wiring the first genuine cross-module consumer surfaced something the
design documents had not fully worked through: **`TrustManager` and
`PenaltyEngine`, once they share the same underlying
`infrastructure.database.Database` core, also share that core's
single-open-transaction guard.** A consumer handler already running
inside `consume_event()`'s open transaction cannot call
`TrustManager.get_confirmed_incidents_since()` or any other method that
opens its own transaction — doing so raises `NestedTransactionError`,
correctly, since two independent connections against the same file
mid-transaction is exactly the hazard that guard exists to prevent
(`infrastructure/database.py`).

**Resolution:** a consumer handler must read everything it needs
directly from the triggering event's own payload, never by calling back
into the publishing module's live API mid-transaction. Concretely:

- `incident.confirmation_changed`'s payload gained a `trust_domain`
  field (`trust_manager/repository.py`) — previously only
  `incident_id`/`previous_confirmation`/`new_confirmation` — so a
  consumer never needs to ask Trust Manager anything further about the
  Incident it already has an id for. (Phase 2.5 later extended this
  further with `rule_group_id`/`intrinsic_severity`/`cooperation_*` for
  Extension's own needs — see `penalty_engine/README.md`.)
- `PenaltyEngine` gained
  `_consume_confirmed_incident_in_transaction(tx, incident_id, trust_domain, rule_group_id, intrinsic_severity, cooperation, now)`
  — a narrower sibling to `start_window_if_eligible()`/`consume_confirmed_incident()`
  that operates entirely against a given, already-open `Transaction` and
  never calls another module's public API. This is what
  `build_consumer_registry()`'s handler actually calls. (Named
  `_start_window_from_confirmed_incident_in_transaction` when first
  introduced in this phase; renamed and extended in Phase 2.5 once
  Extension unified window-starting and window-extending into one
  consumption path.)

**Why this is the right fix, not a workaround:** it is a direct
application of `implementation_conventions.md`'s own Interpretation
Handoff Pattern (Section 3) — "Domain B reads the judgment through
Domain A's narrow API, never the raw facts" already implied that the
judgment itself should be self-contained. What this integration made
concrete is that "self-contained" must mean *transactionally*
self-contained too, not only semantically — a consumer cannot assume it
can freely re-query the publisher mid-reaction. Verified directly by
`tests/system/test_startup.py`, which confirms a `PenaltyWindow` is
created purely through `on_system_startup()`'s real event wiring — not
by calling `start_window_if_eligible()` directly — with no
`NestedTransactionError` anywhere in that path.

**Consequence for every future consumer handler in this system:** the
same discipline applies — an event's payload must carry everything its
known/anticipated consumers need, and a handler must never call another
module's transaction-opening public method from inside its own. This
precedent was already exercised twice more within this same project,
not merely anticipated: Phase 2.5 (Extension) extended
`incident.confirmation_changed`'s payload further (`rule_group_id`,
`intrinsic_severity`, `cooperation_*`) for `should_extend()`'s own
needs, and Phase 2.6 (Recovery Plan) wired a *second, independent*
consumer relationship (Penalty Engine → Recovery Plan) needing no
payload extension at all, since the triggering `penalty_window.*`
events were already shaped with enough information — see
`recovery_plan/README.md`'s own design notes for why that is itself a
small piece of evidence the discipline converges. The same will apply
to every future Activity Authorization/Hygiene Privilege/Goal
Management consumer.

**A second, related finding surfaced only once a second consumer
existed** (Phase 2.6): a single `process_pending_events()` call
originally processed only the batch of events that existed at the
moment it was invoked — a cascade (one handler's side effect publishing
a new event a *different* handler needs to react to) would not
propagate within the same call. Fixed by looping until a claim round
returns nothing new; see `recovery_plan/README.md` for the full account
and the test that verifies it.

## What is deferred

- **Steps 3-5 of the full startup sequence** (Activity Authorization,
  Hygiene Privilege, Goal Management) — added when their respective
  modules exist.
- ~~**A registry entry for `should_extend()`/Extension**~~ — **delivered
  in Phase 2.5**: `should_extend()` is wired into the SAME
  `"incident.confirmation_changed"` → `"penalty_engine"` registration
  as window-starting — one unified consumption handler, not a second
  registry entry, since Extension is Penalty Engine's own logic, not a
  separate module. See `penalty_engine/README.md` for how the payload
  was further extended (`rule_group_id`, `intrinsic_severity`,
  `cooperation_*`) to keep this handler transactionally self-contained.
- **Consumer/publisher running as a genuinely separate, continuously
  polling process** — `process_pending_events()` is called once, at
  startup, in this slice. A scheduled/background publisher loop
  (running periodically during normal operation, not only at startup)
  is a natural next addition once the Discord bot's own event loop
  exists to host it.

## A coupling concern noted, deliberately not restructured (Phase 2.7 review)

A focused post-Phase-2.7 architectural review found that
`build_consumer_registry()` calls eight underscore-prefixed
("private," by Python convention) methods across `penalty_engine` and
`recovery_plan`. The "narrow public API" discipline
(`implementation_conventions.md` Section 3) that this project applies
between domain modules does not actually hold at this composition
layer — it's bypassed by naming convention, not enforced structurally,
and every new consumer registration adds to the same list.

This is real, and worth knowing about. It is NOT fixed here, on
purpose: the tx-scoped `_*_in_transaction` methods exist specifically
*for* callers like this one (a consumer handler needing to act inside
an already-open transaction, per the `NestedTransactionError` finding
above) — there is no obviously better shape for that relationship
without inventing a new abstraction (a formal "internal API for
consumer handlers" contract, versioned separately from the public one)
ahead of having more than three modules to observe the pattern across.
Per this project's own discipline (`implementation_conventions.md`
Section 15's "does any cross-module consequence flow through it?"),
that abstraction is deferred until it's needed a few more times, not
designed speculatively now. If a future module's signature change here
breaks silently, that's the concrete cost of this deferral — accepted
consciously, not overlooked.

## Keyholder activity watch (D120, owner 2026-12-05)

`keyholder_activity.py`: every 3 hours, the keyholder account's last online time (chaster/README.md, "The keyholder account's activity").
From 5 days without being online the owner gets one notice a day (kind `keyholder_activity`) to sign in to chaster.app as that account;
from 7 days, when Chaster already shows every wearer "Your keyholder is inactive", the notice also comes in quiet hours. A hidden online
status is unknown and says nothing. Wired in `bot/discord_bot.py` for the owner's bot only (one keyholder account serves every wearer). What keeps the account online is
`windows/keyholder_browser.ps1` (owner's choice); this watch is the check that it still works.


## Single-account mode (D122, owner 2026-12-05)

`single_account.py` `apply(config, core, connections)` runs once at startup, before anything is built. With `CHASTER_SINGLE_ACCOUNT=true` the
connected account defaults to `OWNER_USER_ID`'s and `OWNER_CHASTER_ACCOUNT_ID` to that account; multi-wearer, Chaster chat and the keyholder
activity watch are off (each needs the coach's own account); lock actions (execution, penalty barrier, extension guard, exemption openings)
stay off until the test-lock check has passed for the connected account. Without the flag it only names a likely wrong setup (the connected
account is the owner's own). `keyholder_lock_source.py` and `owner_lock.py` take `single_account`: the observation is marked
`self_controlled` only when the lock passes `check_own_lock`, and `auto` finds his newest active, non-test self-lock.

## His install only (2026-12-05)

`his_install.py`: the startup one-offs about the owner's own days, timetable and locks (the 26-28 Nov corrections, the 29 Nov self-report
card, his school-day ends and weekend quiet hours, the timer to 0 on his newly picked-up locks) run only when `OWNER_USER_ID` is his. Internal
ids are random per install, so another person's computer never gets them (tests/system/test_his_install.py checks each call is gated).


## The release token's day (D125, owner 2026-12-06)

Owner: "seeing the consequences of my actions does more than the uncertainty" ("Yes, build it"). `release_token_forecast.py` projects the day
whose midnight evaluation brings the token balance to one release (`TOKEN_COST`), at a clean day's progress (the average of the clean,
unpaused days of the last 14; else `daily_progress` with no goals). Inside the daily evaluation's own transaction it compares "this day had
been clean" with what happened and, when the day moved later, queues one DM naming the day, the reason and the old and new day. Clean and
paused days say nothing. Never the pool, the token count or a release hour. `DailyEvaluationTask.release_forecast` is on for his install only
(`is_his_install`); other wearers did not make this rule. D181 (owner, 2026-12-11): `get_expected_release_token_day()` gives the same day to
`release_status.py`, so his bot also names it whenever he asks when he'll be released.


## A missed workout costs another day (D127, owner 2026-12-06: "1 clean day")

Owner: "I will always eventually get released even if I missed all the workouts, but it will take significantly longer." A missed task is
warning-only (never a Penalty Window), so release stays reachable; `DailyEvaluationTask._training_forfeits` adds the "longer": each full
training session whose missed-task finding was confirmed that day (not withdrawn) takes one clean day's progress
(`release_token_forecast.clean_rate_in_transaction`) off the pool, through the day's `cost`, on top of the day earning nothing. Short
sessions never cost. `training_miss_cost` is on for his install only.

## Uncaged days (D140, owner 2026-12-07: "Scale by caged hours, but not the part of the tokens that I deserved (like workout)")

Live: on Fri 4 Dec a school exemption kept him out of the cage about 20 hours and the day still counted in full. `DayFacts.caged` is the share
of the local day the lock was NOT open for an exemption (`exemptions.service.get_uncaged_spans`, overlaps counted once; health and hygiene
never count). It multiplies the clean-day progress (`token_pool.apply_day(scale=...)`) and the clean-week bonus; training, the week bonus,
raises, board rewards, surprises, edging and sleep are his in full. The streak is untouched and it never costs anything. A scaled day is
logged as a decision.

## The seal check (D168)

`seal_check.py`: a wearer who keeps a backup key behind a numbered seal can have the seal checked whenever they want; the bot never asks for it. `start` gives two words for the paper
(valid 24 hours, used once), `handle` reads a photo only while such a check is open, `press` takes the answers. The number is kept in `seal_checks` (migration 123), the picture never.
A number that is one digit off is read from a second photo first. Another number, a missing or an open seal raises no signal: the wearer is asked why, and the keyholder gets one line
about it and one with the answer, without the number.

How a picture gets here over Chaster: `messaging/chaster_adapter.py` `picture_urls` (the message's `attachments`) and `fetch_pictures`, then `ChasterConversationClient.download_picture`
(https on `chaster.app` hosts only, no redirects, at most 10 MB, the token only to the API host). One that can't be opened is logged with its host and answered. The chat model never sees a
picture and is told so.

## The keyholder writes first (D188)

`conversation_starter.py` owns `conversation_starts` (migration 127). Once a day, in the wearer's free time while the bot runs, `ApplicationService.write_first`
asks the model for one or two sentences that pick up something they told her, and it goes out as a `conversation` notification. Not when either side wrote in
the last 3 hours, while a check-in waits for an answer, on a vacation, or within 45 minutes of quiet hours. Every wearer, behind their `chats` switch; not in a Penalty Window, and for the owner not while he owes an apology (D186).

`daily_evaluation.DailyEvaluationTask._look_again` (D187): the newest evaluated day is evaluated again when a check-in of it was excused afterwards and that was all
that kept it from being clean; only without tokens and when nothing else changed the pool or the streak since.

D300 (2026-12-25): `says_no_time` also reads "excused from today's workout" and "just for today"; `own_fault` does not count another wearer's missed workout once they had asked to skip it. A one-word "Alone" answers the open alone question (`obedience.service.alone_in_words`).
