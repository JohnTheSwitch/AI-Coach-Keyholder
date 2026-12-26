# tenancy

Multi-wearer support (v0.39 Phase E). Architecture (approved): one tenant per managed person, each with its OWN isolated SQLite database, all in one process; the
core domain modules are untouched. See `docs/architecture/dual_role_and_messaging_proposal.md` sections 10-11.

**Phase E1 (this package): the shared platform layer.** Off unless `ENABLE_MULTI_WEARER=true`; with the flag off nothing here is built and the running system is unchanged.

- `platform_db.py` + `migrations/001_platform.sql`: a small separate SQLite file (`PLATFORM_DB_PATH`, default `platform.sqlite` next to the main database). It holds the tenant
  registry, the global halt and a lifecycle audit, nothing else (no goals, Trust, lock data, tokens or message text).
- `registry.py` `TenantRegistry`: `bootstrap_tenant_zero` (registers the existing system as `tenant_0`, idempotent, never touches its database), `invite` (keyholder),
  `accept` (the wearer, in their own Discord DM), `suspend` / `resume` (keyholder pause), `remove` (keyholder, unilateral) and `leave` (wearer, unilateral), `pair_lock`.
  Statuses: `invited -> active <-> suspended`, `removed` (terminal). Only an ACTIVE tenant is "managed": a suspended or removed tenant's management and polling stop at
  once. Tenant zero can be neither removed nor left. The cap (`TENANT_CAP`, default 5) counts every non-removed tenant, tenant zero included. Every change is a
  compare-and-set transition with an audit row in `tenant_events` in the same transaction.
- `router.py` `TenantRouter`: a pure lookup from a Discord id (or Chaster account id) to `active | invited | suspended | unknown`. A removed tenant looks like a stranger.
  The Discord wiring that uses it comes with E3.
- `halt.py`: `PlatformHalt` (one switch for every tenant) and `CombinedHalt` (halted when the platform OR the tenant's own halt is set). Both fail closed.
- `admin.py` `TenantAdmin` + `python -m cli tenants list|invite|suspend|resume|remove|halt|unhalt`: owner operations. Every mutation needs `--owner-id` equal to
  `OWNER_USER_ID` (constant-time compare; unset refuses everybody), refusals are audited; `remove` needs `--yes`; `list` is read-only.
- `services.py` `open_platform_services`: opens the platform database, registers tenant zero (reading only the owner's Discord id from the main database) and holds the
  registry, router, halt and the SHARED keyholder token manager. The keyholder (bot) Chaster connection stays in tenant zero's database: Chaster refresh tokens rotate, so
  exactly one place may own that connection, and every tenant will use it through this one manager.

The package imports no domain module (AST-guarded); only `bot/`, `cli/`, `system/` and tests may import it.

Phase E2 (in `system/`, not here, because the factory must import the domain modules): `tenant_factory.py` builds an isolated runtime per ACTIVE tenant, `tenant_loops.py` runs one staggered
periodic loop per tenant and stops it the moment the tenant stops being managed; a new tenant's execution starts halted (`python -m cli tenants execution <id> clear ...`). See the proposal, section 12.

Phase E3 (`system/tenant_gateway.py`): Discord routing by author id, the invitation DM and `accept` / `decline`, the wearer commands `halt`, `resume` and
`leave` / `leave confirm`, per-tenant message logging (platform migration 002). See the proposal, section 13.

Phase E4 (`system/managed_lock_source.py`, `system/lock_pairing.py`): each tenant's lock is observed through the keyholder search and only after the pairing check
(active tenant, confirmed pairing, the paired lock and wearer, the bot as keyholder, `locked`); the owner pairs with `tenants pair`, the wearer confirms with `confirm lock`
(platform migration 003, main migration 035). See the proposal, section 14.

Phase E5: per-tenant Chaster chat (each tenant's own chat stack over its own database, identity = the confirmed pairing) and the shared keyholder
request budget (`chaster/api_budget.py`, `CHASTER_API_BUDGET_PER_MINUTE`). See the proposal, section 15.

Phase E6: `archive.py` moves a removed tenant's database to `tenants/archive/` (read-only, after a 5-minute grace; platform migration 004), plus isolation
hardening and an end-to-end isolation audit test. Operator runbook: `docs/operations/multi_wearer_runbook.md`. See the proposal, section 16.


## Feature parity for additional wearers (owner, 2026-11-13; one slice at a time)

1. **Trust domains and the daily evaluation (done).** An additional wearer's database had no Trust domain, so their daily evaluation, check-in
   level and supervision never ran. `TenantFactory.build` now creates the domains the tenant configuration names
   (`trust_manager.domain_admin.ensure_domains_with_consent`), each with its consent record first, quoting the invitation the wearer accepted
   (which names their trust records). Only an ACTIVE tenant is ever built; a rebuild creates nothing twice.
2. **The wearer's own time zone and public holidays (done).** The wearer sends `timezone <IANA name>` (e.g. `timezone Europe/Berlin`) and
   `holidays <country code|none>` in their DM; bare `timezone` / `holidays` shows the current value. `system/wearer_locale.py` validates them
   (a region IANA name or `UTC`; a country the `holidays` package supports) and stores them in the tenant's own database (migration 061,
   `wearer_locale`). `tenant_config` applies them over the owner's APP_TIMEZONE / HOLIDAY_COUNTRY, so quiet hours, the workday, check-in slots,
   the evaluated day and the release windows follow the wearer's clock; a change drops the runtime and the next reconcile rebuilds it. A setting
   never made falls back to the owner's. The welcome text after `accept` asks the wearer to set both first.
3. **The notification queue (done 2026-11-14).** Each additional wearer gets the owner's outbound queue over their OWN database
   (`TenantFactory._notifications`): retries, the wearer's own quiet hours (an unreadable layout holds routine notices), and delivery that
   reaches only that wearer's Discord DM (any other user id is undeliverable). The tenant loop delivers once per cycle, so it inherits the
   stagger and stops the moment the tenant is no longer managed. Through it the wearer now gets what they never got before: penalty notices
   (warning, window started / extended / resumed / ended), check-in warnings and release notices (immediate). Built first because the next
   slices (exemptions, detector questions, photo check-ins) all speak through it.
4. **Buttons for additional wearers (done 2026-11-14).** The gateway now carries a reply's buttons and follow-up cards (before, with
   multi-wearer on, every button was dropped, the owner's too), and a DM button pressed by an additional wearer goes to the facade of the
   same scope in that wearer's runtime (`system/tenant_dm_actions.py`, `TenantRuntime.dm_actions`), never to the owner's.
5. **Exemptions and hygiene openings (done 2026-11-16, work queue Q5).** `TenantFactory._exemptions`: the owner's ExemptionService over
   the wearer's database, decided by the same judge (no keyholder button), hygiene openings by the wearer's own hygiene Trust. An opening acts
   only on the tenant's CONFIRMED paired lock (`Tenant.lock_ready`), held by the platform keyholder, and only after the owner cleared THIS
   tenant's execution halt (`system.composition.build_tenant_exemption_opening`; the halt is seeded halted and fails closed). The relock
   picture, lines and recovery tasks stay owner-only. Exemptions are ticked by the tenant's periodic cycle.
6. **The detectors and the judge (done 2026-11-16, Q6).** `TenantFactory._detectors`: hygiene misuse, lock claims and emergency reviews
   through the wearer's OWN Chaster connection (the watches list the locks the wearer wears), the same question-and-judge path, incidents in
   the tenant's own Penalty Engine. Without the wearer's connection nothing is watched. Run once per tenant cycle; the infraction and
   hygiene buttons route to them; a late exemption relock is raised through them.
7. **Photo check-ins (done 2026-11-16, Q7).** Wired through the wearer's own connection; off until the wearer sends `photo check-ins on`
   (the consent fails closed); none during their wear exemption.
8. **Confessions (done 2026-11-16, Q8).** A hygiene confession takes the owner's deterministic path (offered as a self-report with the same
   buttons).
9. **The coach and the spot checks (done 2026-11-16, roadmap slice 8 / Q9; migration 085).** The invitation now discloses the coach and the
   spot checks (`COACH_DISCLOSURE`); the tenant gets the Honesty domain at acceptance, the coach (behind ENABLE_COACH, like the owner's) and
   spot checks on its confirmed paired lock, on by default; `proof checks off` / `proof checks on` switch them immediately
   (`proof_check_switch`). Spot checks need the detector questions, so the wearer's Chaster connection.
10. **Feature switches and the 24-hour switch-off wait (done 2026-11-16, owner: multi-wearer first).** `TenantFactory._switches`: the
    wearer's own `features` and G3's opt-out wait over their database; the opt-out question is ticked by the tenant cycle.
11. **Lines (done 2026-11-16).** `TenantFactory._lines`: lines for every confirmed incident in the wearer's database, typed in the DM
    (paper lines stay owner-only), swats or a written request instead; owed lines hold the next hygiene opening and a release; the
    wearer's `lines` switch applies. The tenant cycle drains them as an extra outbox consumer.
12. **Obedience tasks (done 2026-11-16).** `TenantFactory._obedience`: the daily task on the wearer's confirmed paired lock through their
    spot checks, misses through their own detector questions. Their limits and gear are not known yet, so `erotic_tasks` and `workouts`
    start OFF (seeded once, never over the wearer's own choice) and the gear list starts EMPTY (`gear add`). The training plan is the
    owner's programme, so they never get it: `workouts on` waits for a plan of their own, written by the owner and approved by them, and
    `temptations on` for a temptation of their own approved the same way (2026-11-17; `custom_tasks/`, `TenantFactory._temptations`). Their erotic
    tasks are only their own, written by the owner from their limits and approved by them (2026-11-17, `custom_tasks/`).
12b. **Everything else, if they choose (done 2026-11-17).** `TenantFactory._recovery_paper_review` and `_obedience`: recovery tasks
    (`recovery_tasks`, seeded off), lines on paper, the weekly review (with the coach), health uses counted (G2), the task board
    (`GENERIC_BOARD`, `task_board` seeded off) and the read-only Chaster tool over their own connection. Extra passes run from
    `TenantRuntime.extra_ticks` in the tenant cycle.
13. **Earning the release, the release window and the relock picture (done 2026-11-16).** `TenantFactory._release_and_relock`: a token
    waits for the day's verified training session or the release lines; with the wearer's own Chaster connection, the 2-hour release
    window (behind their `release relock` switch, ticked by the tenant cycle) and the relock picture after a planned hygiene opening
    while their hygiene Trust is below 0.70. Without the connection neither runs (unknown never counts against them).


## Joining over Chaster (owner, 2026-11-28)

A stranger who messages the keyholder account becomes a join request the owner approves or ignores (`messaging/join_requests.py`); nothing
is sent to them before. Approve = `TenantRegistry.invite_chaster` (a tenant with a Chaster account and no Discord id) and the invitation in
their Chaster conversation; they answer `accept` / `decline` there (`TenantGateway.chaster_invited`, called from the keyholder inbox watch,
which never forwards a wearer's own chat). `accept_chaster` / `leave_chaster` mirror the Discord ones. `TenantFactory.build` gives such a
wearer a `chaster` identity, sets their route to their Chaster conversation once, and sends their notices (`NotificationDelivery`
`chaster_router`) and check-in prompts (`chaster_send`) there, buttons as numbered answers; their messages are handled in full
(`handle_message_as`, `ActionDispatcher` over the runtime's own `dm_actions`).



## Readiness check (D119, owner 2026-12-05: "I want multi wearer to be completely functional")

`tests/system/test_chaster_wearer_e2e.py` drives a wearer who joined over Chaster only through the real tenant runtime: their route is
Chaster from the start; onboarding, the gateway commands (`timezone`, `halt`, ...), wearer commands and the conversation are answered
there; a notice with buttons arrives with its card as a picture (D117, `messaging/README.md`) and its numbered answer presses the button;
nothing goes to Discord. Fixed by the audit: the gateway commands over Chaster (`shared.chaster_pre`) are wired whenever the gateway exists,
no longer only with the keyholder inbox watch; lock-day milestones for every wearer (`milestones/README.md`).

To switch it on live: `ENABLE_MULTI_WEARER=true` in `.env`, restart, then `py -m cli tenants list` (see
`docs/operations/multi_wearer_runbook.md`). A stranger who messages the keyholder account on Chaster then comes to the owner with
Approve / Ignore; a Discord wearer is invited with `invite <discord id> <name>`.


## Every feature for any wearer (D151, owner 2026-12-08: "Make sure that every feature is available for any user")

`TenantFactory` now also wires, over the wearer's own database:

- the coach's "Done?" question at the end of a commitment's time (`coach_dm.queue_asks` as an extra tick; before, a commitment another
  wearer made was never asked about);
- "what is holding my release?" (`system.release_status.ReleaseStatus`), today's tasks (`todays_tasks` and `ObedienceTodayContextProvider`)
  and their paired lock as the keyholder sees it (`held_lock`, `HeldLockContextProvider`, from `ManagedLockObservationSource.get_latest`);
- the morning Sleep Score screenshot behind a `sleep score` switch, off at the start (`SleepPhoto(enabled=)`); a short night eases their own
  training plan;
- `schedule` (`ScheduleSettings` over their database, answered with `features`): their day ends, weekend wake time and week. PE days,
  days without the daily task and optional-task days are per wearer (`schedule pe|no task|optional ...`, migration 118); another wearer
  starts with none, his are seeded on his install. Adding a PE or task-free day waits 24 hours while locked (`opt_outs`, `schedule:week:`);
- G5, the review of a health opening or exemption when a stored fact puts it in doubt (`claim_review_signal`), when their Honesty domain
  exists;
- A5, more photo check-ins on a long lock, from their paired lock's days (`ManagedLockObservationSource.lock_days`).

Claude's review covers them: `tamper-review` lists every managed wearer's open reviews and acts in their database with `--tenant`.

The gateway path now passes Discord pictures on (it dropped them, so turning multi-wearer on would have stopped the owner's own
screenshots being read). Pictures in Chaster messages are not read yet: the inbound message's attachment shape has not been checked, so
a wearer on the Chaster channel cannot use the Sleep Score or Duolingo screenshots.

Operator and platform pieces stay the owner's alone, by design: the tamper and settings watches, the update and model watches, the
keyholder activity watch, toy control (Intiface runs on his PC).

## Their kinks (D152)

Each wearer's erotic tasks follow their own kink profile and the shared catalogue (`kinks/README.md`), beside the tasks the owner writes
for them (`custom_tasks/`). The questionnaire is sent once while their profile is empty.

## A free partner weekend (D153)

The owner can give a wearer one free partner release of 3 hours each weekend (Saturday or Sunday in their time zone, D166), also during a Penalty Window:
`py -m cli tenants partner-weekend <tenant> --on --owner-id <you>` (`exemptions/README.md`).

## Any wording (D164)

`system/wearer_requests.py` looks for a request in every part of a message, not only in a message that is nothing else. What no reader knows, but may be a request
(`system/wearer_intent.py may_be_a_request`), goes to the local model with a short prompt of its own; it answers one label. `Everyday._what_they_mean` then asks
("Have you done your task?", 1 = Yes, 2 = No) when that is possible now. Nothing happens without the yes; a doubt, several labels or a failure leave an ordinary message.

## Tasks without photos (D162)

`py -m cli tenants task-photos <tenant> --off --owner-id <you>`, then restart the bot: this wearer's tasks need no photo and no community vote
(`obedience/README.md`). The bot tells them once by itself.

## Messages sent while the bot was off (D154, live 2026-12-10)

Discord never redelivers a DM sent while the bot was offline. With multi-wearer on, the catch-up at start (`_replay_missed_dms` in
`bot/discord_bot.py`) was skipped altogether; now it goes through the gateway for the owner and every wearer on Discord, each from the last
message handled in their own database, at the time it was sent (at most 3 days back, 30 messages). A picture without text counts as a message.
Someone only invited has no database yet, so an `accept` sent on Discord while the bot was off must be sent again. Chaster messages are polled
and don't need this.

## Whose lock is it (D156, 2026-12-10)

The keyholder account holds the locks of every wearer. The owner's own services (photo check-ins, community review watch, extension guard, review
consent) use `chaster.lock_directory.own_locked_ids`: only the locks he wears, by `OWNER_CHASTER_ACCOUNT_ID`. An additional wearer's lock is read and
acted on only through their own runtime, after they accepted and confirmed the pairing. `system/owner_lock.py` tells the owner once about a held
lock that isn't his: an invited person needs to accept, a wearer needs the pairing, and only a person nobody invited is to be released.

## A wearer's first messages (D157, live 2026-12-10)

- **How to get into the lock** (D305, live 2026-12-26): asked for a lock password, the model claimed to keep one. While no lock is connected,
  code answers (the bot holds no password; it comes from whoever invited them) and tells the keyholder account that they are waiting.

- **Settings in plain words, several at once** (`system/wearer_settings_text.py`): `Timezone eastern USA. Public holidays US`, `kinks ...` and
  `limits ...` lines are found in any message, on Discord and Chaster, also before onboarding is done. Kinks and limits count only at the start
  of a line, a zone or a country only when it is understood for certain. The rest of the message goes on to be answered: it may hold a health need.
- **Settings dropped before** (`system/wearer_settings.py`): while nothing of theirs is set yet, the build of their runtime looks for settings in
  their own stored messages of the last 7 days, saves them once and tells them what was saved and what was not understood.
  Hard limits are recovered on their own (D259, live 2026-12-20): while no hard limit is saved, every `limits hard` line of theirs from those
  7 days is added, none replacing another, even when other settings were saved. A numbered answer (`1. Limits hard ...` then `2. ...`) is read
  too, and the next numbered line ends the limit.
- **The next step** (`system/wearer_next_steps.py`): what is still open (time zone, holidays, hard limits, kinks, gear, the lock) is listed at the
  end of onboarding and when they ask what is next. With nothing open the conversation answers.
- **A stop asked for by their own message** (`tenant_loops.stop_tenant`): a new time zone or `leave confirm` over Chaster stops the runtime from
  inside its own loop. That loop now answers the messages it already took and then ends by itself; nothing else of it runs.
- **Their first day** is the one they accepted on (`DailyEvaluationTask.first_day`). The day before was once evaluated as clean and fully caged
  for the first wearer (a small head start in their pool); it was left as it is.

## Pairing by itself (D158, owner 2026-12-10)

`system/owner_lock.py` sees every lock the keyholder account holds (at most every ten minutes). A lock worn by an active wearer is paired and
confirmed by `LockPairingService.pair_proven` without `tenants pair` and without `confirm lock`, only when Chaster proves it is theirs: they
accepted the invitation from the account that wears it, or their own connected account is that one. Never a test lock, never a lock they rejected
or the owner unpaired (the audit in `tenant_events` names it), and never instead of a paired lock that is still held. The wearer is told once, with
`halt` and `reject lock`; the owner is told once. A pairing allows nothing by itself: a new wearer's execution stays halted until the owner clears it
(`tenants execution <id> clear`).

A wearer who joined over Chaster keeps their account when a pairing is removed (before, `reject lock` made them a stranger), and `tenants pair`
refuses a lock worn by somebody else's account.

## Being let out and locking again (D159, owner 2026-12-10)

- **Out.** Hygiene openings, exemptions, partner releases and earned releases all use Chaster's hygiene opening on the paired lock; nothing unlocks it
  (`exemptions/README.md`). They are told once how (`ways_out`), when the lock is connected and their execution is cleared.
- **Relocked.** The same lock goes on: still paired, still frozen. `tests/system/test_let_out_and_relock.py` runs it three times over.
- **The lock ended** (Chaster's emergency unlock, or the owner released them). `ManagedLockObservationSource.known_unlocked`: no check-ins, a paused
  day, no spot check or task on the old lock, and the gates treat them as unlocked, as for the owner since 2026-11-18. Never read is never
  "unlocked".
- **A new lock** is paired by itself (D158), frozen at the first sighting, and works the same way.
- **Leaving or `reject lock`.** A lock the bot froze can't be opened by the wearer, so they are told that and the owner is asked to unlock it in Chaster.

## In their own sentences (D160)

Gear lists, kinks in full sentences and "should I add tasks?" are read by `system/wearer_words.py` after the commands and before the model, and
saved through the modules that own them. The reply lists what is stored. A sentence can set or add a limit, never lift one. Gear words never rate a
kink. The model gets the saved profile read-only (`wearer_profile`) with who gives the tasks, and may not claim to have saved anything.

## Everyday requests (D161, 2026-12-10)

`system/wearer_requests.py` reads whole messages, `system/wearer_everyday.py` carries them out through the commands that exist; a model is never involved.

- **A safeword** (`red`, "safeword") comes before everything else: today's open tasks end as a health need, with no consequence.
- **Switches in any polite form**, "can I have a task?", "I'm back" (only while the lock is open), "I want to stop" (every way to stop).
- **Hours** mentioned in any message are kept and confirmed in one line under the reply.
- **Questions about the rules** (`system/wearer_rules.py`) get fixed answers; no release time, score or pool figure is in them.
- **Consent to the photo vote.** `erotic tasks on` first says that Chaster's community votes on the photos and starts only after a yes. Somebody who
  switched them on before that was asked once, and the tasks were off until the answer.
- **The lock of a wearer who joined over Chaster** is read by the keyholder: they have no connection of their own, need none, and the model gets no
  status tool that would send them to `chaster connect` (`lock_read_by_keyholder`).

## Moving from Chaster to Discord (D275)

A wearer who joined over Chaster can continue on Discord with the same tenant, database and user (`system/discord_move.py`). `chaster_account_id`
stays who they are for the lock (`Tenant.joined_over_chaster`), `moved_to_discord_at` marks the move, and `discord_moves` holds the one-time code
as a hash. `py -m cli tenants offer-discord <tenant> --owner-id <you>` shows the offer, `--yes` sends it.
