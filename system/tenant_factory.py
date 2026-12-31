"""
system/tenant_factory.py

The tenant factory (v0.39 Phase E2): turns one ACTIVE registry entry into a fully isolated runtime. A tenant owns its OWN SQLite file (`tenant_<id>.sqlite`),
its own migrations, startup lease, users, Trust/Penalty/Goal state, conversation memory and queue, ApplicationService and periodic wiring. Nothing mutable is
shared between two tenants; what IS shared is stateless or platform-owned: the language model, the OAuth client, the Chaster lock client, the platform-wide
halt and the single keyholder Chaster connection (Chaster refresh tokens rotate, so exactly one place may own it).

Tenant zero (the owner) is NOT built here: it keeps running through the existing single-wearer composition in bot/discord_bot.py, untouched.

Safety defaults for a new tenant:
- Its lock is observed ONLY through `ManagedLockObservationSource` (keyholder search + pairing check, Phase E4); without a confirmed pairing
  nothing is observed and nothing can act.
- Its execution runtime starts HALTED (an empty execution_control row counts as halted); the owner enables it explicitly
  (`python -m cli tenants execution <id> clear --reason ...`).
- The Chaster LLM tool and the Chaster chat channel are not enabled for tenants yet.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, time as datetime_time, timedelta
from pathlib import Path
from typing import Callable

from application.models import IncomingMessage, OutgoingMessage
from application.service import ApplicationService
from application.user_service import UserService
from chaster.lock_client import ChasterLockClient
from chaster.oauth_client import ChasterOAuthClient
from chaster.repository import ChasterConnectionRepository
from chaster.token_encryptor import TokenEncryptor, TokenEncryptorConfigurationError
from chaster.token_manager import ChasterTokenManager
from conversation_engine.context_providers.active_task_provider import ActiveTaskContextProvider
from conversation_engine.context_providers.iron_contract_provider import IronContractContextProvider
from conversation_engine.context_providers.lock_state_provider import LockStateContextProvider
from conversation_engine.context_providers.release_phase_provider import ReleasePhaseContextProvider
from conversation_engine.engine import ConversationEngine
from conversation_engine.subject_queue import SubjectConversationQueue
from core.config import Config
from database.database import Database
from infrastructure.clock import Clock
from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import parse_iso
from infractions.wiring import SLEEP_GAP
from lock_state.repository import LockState
from memory_system.working_memory import InMemoryWorkingMemory
from messaging.no_faults import without_fault
from notifications.queue import drop_lead_while_waiting
from system.composition import RulesExecutionWiring, build_rules_and_execution
from system.managed_lock_source import ManagedLockObservationSource
from system.periodic import run_periodic_cycle
from system.startup import on_system_startup
from system.wearer_locale import WearerLocale, WearerLocaleStore
from task_catalog.repository import TaskCatalog
from task_runtime.repository import TaskRuntime
from tenancy.registry import TenantError, TenantRegistry, resolve_db_path
from trust_manager.domain_admin import ensure_domains_with_consent, named_trust_domains

from infrastructure.pass_errors import log_fallback, log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.system.tenant_factory")

__all__ = ["SharedServices", "TenantRuntime", "TenantFactory", "tenant_config", "coaching_memory_parts", "TENANT_CONSENT_TARGET"]

# The consent_log target of an accepted invitation (= system.tenant_gateway.CONSENT_TARGET, which imports this module indirectly; a test keeps them equal).
TENANT_CONSENT_TARGET = "multi_wearer_keyholder"
ZONE_WAIT = timedelta(days=2)          # D303: how long a connected lock waits for their time zone before the check-ins begin anyway


@dataclass(frozen=True)
class SharedServices:
    """Everything a tenant may share: stateless collaborators and the platform-owned pieces."""
    config: Config
    clock: Clock
    model: object                                           # the conversation model (stateless)
    oauth_client: ChasterOAuthClient | None
    lock_client: ChasterLockClient
    keyholder_connections: ChasterConnectionRepository | None
    keyholder_token_manager: ChasterTokenManager | None
    platform_halt: object | None                            # anything with is_halted()
    check_in_sender_factory: Callable[[Path, CoreDatabase], object] | None = None   # Discord delivery bound to the TENANT's database
    check_in_complete: Callable[[str, str], str] | None = None                       # rubric classifier completion (stateless)
    # Phase E5: the keyholder token manager for BACKGROUND traffic (observation, searches, chat), wrapped by the shared API budget; the plain
    # `keyholder_token_manager` above is the execution plane's (essential lane). Chat is per tenant and needs ENABLE_CHASTER_MESSAGING.
    keyholder_background_tokens: object | None = None
    chat_enabled: bool = False
    conversation_client: object | None = None
    # Multi-wearer parity 3 (owner, 2026-11-13): (wearer user id, Discord id) -> an async `deliver(notification)` that reaches ONLY that wearer's
    # Discord DM. With it each tenant gets its own notification queue (its own database) and its notices go through it: penalty notices, check-in
    # warnings and release notices, with retries and the wearer's own quiet hours.
    notification_delivery_factory: Callable[[str, str], Callable] | None = None
    # Owner, 2026-11-28: a wearer on Chaster has the gateway's commands too (halt, resume, leave, timezone, holidays, lock, experience).
    # Filled by the wiring once the gateway exists: {"fn": (tenant_id, text) -> reply | None}.
    chaster_pre: dict = field(default_factory=dict)
    discord_app_id: Callable[[], str | None] = lambda: None        # D275: the bot's own application id, for the links to it
    # D159: `(key, text)` -> the owner's own notification queue, for what only the person with the keyholder account can do by hand.
    notify_owner: Callable[[str, str], None] | None = None


@dataclass
class TenantRuntime:
    tenant_id: str
    db_path: Path
    core: CoreDatabase
    wearer_user_id: str
    application_service: ApplicationService
    wiring: RulesExecutionWiring
    process_id: str
    clock: Clock
    notes: list[str] = field(default_factory=list)
    chat_poller: object | None = None                 # messaging.chaster_poller.ChasterConversationPoller over THIS tenant's database
    chat_adapter: object | None = None
    notifications: object | None = None               # notifications.dispatcher.NotificationDispatcher over THIS tenant's queue (parity 3)
    penalty_notices: dict | None = None               # system.penalty_notices handlers for THIS tenant's wearer (parity 3)
    proof_checks: object | None = None                # proof_checks.service.ProofChecks for THIS wearer (slice 8, work queue Q9)
    proof_tick: int = 0
    last_alive: datetime | None = None                # the end of this tenant's last cycle, also from before the last start (D175)
    detectors: object | None = None                   # infractions.wiring.DetectorWiring for THIS wearer (parity 6, work queue Q6)
    own_words: object | None = None                   # system.wearer_own_words.OwnWords for THIS wearer (D160)
    exemptions: object | None = None                  # exemptions.service.ExemptionService for THIS wearer (parity 5, work queue Q5)
    opt_outs: object | None = None                    # opt_outs.service.OptOuts for THIS wearer (parity 10, owner 2026-11-16)
    features: object | None = None                    # features.service.Features for THIS wearer (parity 10)
    lines: object | None = None                       # lines.service.LineService for THIS wearer (parity 11)
    extra_consumers: dict | None = None               # further outbox consumers of THIS tenant (lines)
    obedience: object | None = None                   # obedience.service.ObedienceTasks for THIS wearer (parity 12)
    custom_tasks: object | None = None                # custom_tasks.service.CustomTasks: their limits and their own approved tasks (2026-11-17)
    temptations: object | None = None                 # temptations.service.Temptations with their own approved texts (2026-11-17)
    release_window: object | None = None              # release_earning.window.ReleaseWindow for THIS wearer (parity 13)
    protocol: object | None = None                    # protocol.service.ProtocolLadder for THIS wearer (parity 14)
    dm_actions: dict = field(default_factory=dict)    # scope -> facade for THIS wearer's DM buttons (system/tenant_dm_actions.py)
    # Owner, 2026-11-17 ("make all the things available for other users, if they choose so"): further passes of THIS wearer, each
    # (name, callable(now)); run once per cycle, a failure stays in its pass.
    extra_ticks: list = field(default_factory=list)
    lock_source: object | None = None                 # system.managed_lock_source.ManagedLockObservationSource of THIS tenant's paired lock
    schedule: object | None = None                    # schedule_settings.service.ScheduleSettings of THIS wearer (D151)
    kinks: object | None = None                       # kinks.service.KinkProfile of THIS wearer (D152)
    silence: object | None = None                     # silence.service.Silence of THIS wearer (D312)

    def handle_message(self, incoming: IncomingMessage) -> OutgoingMessage:
        """The tenant's own application entry (the Discord routing of E3 calls it). It never sees another tenant's data."""
        if self.silence is not None:
            self.silence.heard(getattr(incoming, "received_at", None) or self.clock.now(), self.clock.now())
        said = self.application_service.handle_message(incoming)
        return replace(said, text=without_fault(said.text)) if isinstance(said, OutgoingMessage) else said

    def move_deadlines(self, now: datetime) -> None:
        """D175: nobody can answer a bot that is off, so open questions wait for the time it was off or the PC slept (owner, 2026-11-10; only his own did)."""
        since, self.last_alive = self.last_alive, now
        signals = getattr(self.detectors, "signals", None)
        if since is None or signals is None or now - since <= SLEEP_GAP:
            return
        try:
            moved = signals.extend_for_downtime(down_since=since, back_at=now)
        except Exception:
            log_pass_failure(logger, "Open deadlines of tenant %s could not be moved by the time the bot was off.", self.tenant_id)
            self.last_alive = since                                        # the next cycle tries again
            return
        from audit_log.service import record_downtime                      # D285: also here, so a miss while the bot was off is known as its own
        record_downtime(self.core, down_since=since, back_at=now, deadlines_moved=moved or 0, now=now)
        if moved:
            logger.info("Tenant %s: %d open question deadline(s) moved by the time the bot was off.", self.tenant_id, moved)

    def cycle(self) -> bool:
        """One staggered periodic cycle of this tenant, under its own database lease. False when another instance holds the lease."""
        w = self.wiring
        self.move_deadlines(self.clock.now())              # first: the silence below needs to know how long the bot was off
        if self.silence is not None:
            try:
                self.silence.tick(self.clock.now())        # D312: before anything below asks something of them
            except Exception:
                log_pass_failure(logger, "Whether the wearer of tenant %s has gone silent could not be read; will retry next cycle.", self.tenant_id)
        if self.opt_outs is not None:
            try:
                self.opt_outs.tick(self.clock.now())       # parity 10: switch-offs asked about after 24 h while locked, in this tenant only
            except Exception:
                log_pass_failure(logger, "An opt-out pass of tenant %s failed; will retry next cycle.", self.tenant_id)
        if self.release_window is not None:
            self.release_window.tick(self.clock.now())     # parity 13: never raises (it logs and carries on)
        if self.protocol is not None:
            self.protocol.tick(self.clock.now())           # parity 14: never raises (each pass logs and carries on)
        from system.graduation import graduation_tick       # owner, 2026-11-16: four weeks at Beginner without a severe slip: asked once
        graduation_tick(self.core, self.wearer_user_id, self.clock.now())
        if self.obedience is not None:
            try:
                self.obedience.tick(self.clock.now())      # parity 12: the daily task, on this wearer's paired lock only
            except Exception:
                log_pass_failure(logger, "An obedience pass of tenant %s failed; will retry next cycle.", self.tenant_id)
        if self.temptations is not None:
            self.temptations.tick(self.clock.now())         # owner, 2026-11-17: never raises (it logs and carries on)
        for name, tick in self.extra_ticks:
            try:
                tick(self.clock.now())
            except Exception:
                log_pass_failure(logger, "The %s pass of tenant %s failed; will retry next cycle.", name, self.tenant_id)
        if self.detectors is not None:
            try:
                self.detectors.run(self.clock.now())        # parity 6: the wearer's own detectors and questions, in this tenant only
            except Exception:
                log_pass_failure(logger, "A detector pass of tenant %s failed; will retry next cycle.", self.tenant_id)
        if self.proof_checks is not None:
            try:                                            # slice 8: the same rhythm as the owner's proof loop, once per cycle
                now = self.clock.now()
                self.proof_checks.start_pending(now)
                if self.proof_tick % 2 == 0 and self.proof_checks.get_open_check() is not None:
                    self.proof_checks.poll(now)
                contradictions = getattr(self.proof_checks, "contradictions", None)
                if contradictions is not None and self.proof_tick % 30 == 0:
                    contradictions.run(now)
            except Exception:
                log_pass_failure(logger, "A spot-check pass of tenant %s failed; will retry next cycle.", self.tenant_id)
            self.proof_tick += 1
        return run_periodic_cycle(
            self.core, self.process_id, self.clock, rules_engine=w.rules_engine, executor=w.executor, supervision=w.supervision,
            release_task=w.release_task, check_ins=w.check_ins, daily=w.daily, telemetry=w.telemetry, penalty_notices=self.penalty_notices,
            exemptions=self.exemptions, extra_consumers=self.extra_consumers)


def coaching_memory_parts(config, db_path, core, *, coach: bool = False):
    """(memory service, conditioning preferences, context provider or None, structured sink or None) for ONE database. The service and the
    preferences are always built, so a user can view and erase their memory and use `conditioning` even when the feature is switched off;
    the provider (reading memory into prompts) and the memory sink exist only with ENABLE_COACHING_MEMORY and structured output on; the
    idea-box sink (Phase F3, write-only) only with ENABLE_AI_SUGGESTIONS and structured output on. `coach=True` (Phase J3, the single wearer only) counts as
    structured output: a coach turn is always a JSON reply."""
    from conversation_engine.context_providers.coaching_memory_provider import CoachingMemoryContextProvider
    from coaching_memory.service import CoachingMemoryService
    from release_engine.conditioning import ConditioningPreferences

    memory = CoachingMemoryService(db_path, core=core)
    conditioning = ConditioningPreferences(db_path, core=core)
    structured = coach or getattr(config, "conversation_structured_output", False)
    sinks = []
    provider = None
    if structured and getattr(config, "enable_coaching_memory", False):
        provider = CoachingMemoryContextProvider(get_entries=lambda user_id: [(e.category, e.content, e.created_at)
                                                                             for e in memory.recent(user_id, limit=20)])
        sinks.append(memory.sink)
    if structured and getattr(config, "enable_ai_suggestions", False):
        # Phase F3: the idea box is WRITE-ONLY from here; nothing that builds model context reads it.
        from idea_box.service import IdeaBox
        sinks.append(IdeaBox(db_path, core=core).sink)
    if not sinks:
        return memory, conditioning, provider, None

    def sink(subject_key, parsed, now, user_message=None):
        for one in sinks:
            try:
                one(subject_key, parsed, now, user_message)
            except Exception:
                logger.exception("A structured-output sink failed; the others and the reply are unaffected.")

    return memory, conditioning, provider, sink


def tenant_config(base: Config, *, db_path: Path, wearer_user_id: str, locale: WearerLocale | None = None) -> Config:
    """The tenant's settings: the owner's flags and tuning, but THIS tenant's database and wearer. Settings that name a person of the
    owner's system (check-in user, execution wearer) never leak into a tenant; the keyholder id is the platform's single value.
    Slice 2 (owner, 2026-11-13): the wearer's own time zone and holiday country (`timezone` / `holidays` in their DM) replace the owner's;
    a setting never made falls back to the owner's."""
    locale = locale or WearerLocale()
    zone = {"app_timezone": locale.timezone} if locale.timezone else {}
    days = {"holiday_country": locale.holiday_country} if locale.holiday_country is not None else {}
    answer = {"checkin_response_timeout_minutes": locale.check_in_answer_minutes} if locale.check_in_answer_minutes else {}   # D218
    return dataclasses.replace(
        base, db_path=db_path, chaster_execution_wearer_user_id=wearer_user_id, check_in_user_id=None,
        enable_chaster_messaging=False, chaster_llm_tools_enabled=False, enable_multi_wearer=False,
        **zone, **days, **answer)     # slice 8 (Q9): spot checks and the Honesty domain now that the invitation discloses them and `proof checks off` exists


class TenantFactory:
    def __init__(self, *, registry: TenantRegistry, shared: SharedServices, tenant_dir: str | Path) -> None:
        self._registry = registry
        self._shared = shared
        self._dir = Path(tenant_dir)

    def build(self, tenant_id: str) -> TenantRuntime:
        tenant = self._registry.get(tenant_id)
        if tenant is None or not tenant.is_managed:
            raise TenantError("only an active tenant can be built")
        if tenant.is_tenant_zero:
            raise TenantError("tenant zero runs through the existing composition, not the factory")
        if not tenant.discord_id and not tenant.chaster_account_id:
            raise TenantError("a tenant needs a Discord id or a Chaster account")
        if tenant.archived_at is not None:
            raise TenantError("an archived tenant is never built again")
        s = self._shared
        path = resolve_db_path(tenant, self._dir)
        # Hardening: a tenant database lives directly in the live tenant directory and is never the owner's database.
        if path.resolve().parent != self._dir.resolve() or path.resolve() == Path(s.config.db_path).resolve():
            raise TenantError("refusing a tenant database outside the tenant directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        now = s.clock.now()

        # 1. The tenant's own database, migrated before anything else touches it.
        core = CoreDatabase(path)
        db = Database(path, backup_retention=s.config.backup_retention_count, core=core)
        applied = db.migrate(now=now)
        if applied:
            logger.info("Tenant %s: applied migrations %s.", tenant.id, applied)
        db.ensure_daily_backup(now=now)

        # 2. The wearer's local account inside THIS database (idempotent).
        # Owner, 2026-11-28: a wearer who joined over Chaster has a Chaster identity only (they never need Discord).
        users = UserService(path, core=core)
        wearer = (users.get_or_create_user("chaster", tenant.chaster_account_id, now=now) if tenant.joined_over_chaster else
                  users.get_or_create_user("discord", tenant.discord_id, now=now))
        if tenant.moved_to_discord_at is not None and tenant.discord_id:            # D275: the same person, now also on Discord
            users.link_identity(wearer.id, "discord", tenant.discord_id, now=now)

        # 2b. Owner, 2026-11-13: the Trust domains this tenant's configuration names, created once with consent: the accepted invitation names
        # the wearer's trust records. Without them the daily evaluation, the check-in level and supervision never ran for an additional wearer.
        from system.tenant_gateway import invitation_shown          # lazy: the gateway imports this module
        from system.wearer_settings import recover_dropped
        recovered = recover_dropped(core, wearer.id, now)          # D157: before the time zone below is read
        locale = WearerLocaleStore(core).get()
        cfg = tenant_config(s.config, db_path=path, wearer_user_id=wearer.id, locale=locale)
        created = ensure_domains_with_consent(core, named_trust_domains(cfg),
                                              explanation=invitation_shown(tenant), comment="tenant: accepted invitation", now=now)
        if created:
            logger.info("Tenant %s: created the Trust domains %s.", tenant.id, created)

        # 3. Wearer-side Chaster objects live in the tenant's database; the keyholder side is the platform's.
        connections = tokens = None
        if s.config.chaster_token_encryption_key and s.oauth_client is not None:
            try:
                connections = ChasterConnectionRepository(path, core=core, encryptor=TokenEncryptor(s.config.chaster_token_encryption_key))
                tokens = ChasterTokenManager(connections=connections, oauth_client=s.oauth_client)
            except TokenEncryptorConfigurationError:
                logger.error("Tenant %s: Chaster token encryption is misconfigured; Chaster is off for this tenant.", tenant.id)

        # 4. Conversation stack: a fresh memory, queue and context providers over THIS database only.
        memory = InMemoryWorkingMemory(max_exchanges_per_subject=10, max_characters_per_subject=8000)
        lock_state, task_runtime, task_catalog = LockState(path, core=core), TaskRuntime(path, core=core), TaskCatalog(path, core=core)
        providers = (LockStateContextProvider(lock_state=lock_state), ActiveTaskContextProvider(task_runtime=task_runtime, task_catalog=task_catalog))

        # 5. Rules / execution / release / check-ins / daily evaluation for this tenant.
        # The tenant's lock is observed through the keyholder search and only after the pairing check (Phase E4).
        source = ManagedLockObservationSource(
            path, core=core, get_tenant=lambda tid=tenant.id: self._registry.get(tid), wearer_user_id=wearer.id,
            keyholder_user_id=s.config.chaster_execution_keyholder_user_id, keyholder_tokens=s.keyholder_background_tokens or s.keyholder_token_manager,
            keyholder_connections=s.keyholder_connections, lock_client=s.lock_client, clock=s.clock,
            wearer_tokens=tokens, wearer_connections=connections)
        sender = s.check_in_sender_factory(path, core) if s.check_in_sender_factory is not None else None
        # The Chaster channel for additional wearers (owner, 2026-11-28: Chaster is their default): the chat stack is built first, so notices
        # and check-in prompts can go there, buttons as numbered answers.
        chat = self._chat_stack(tenant.id, path, core, wearer.id, connections, chaster_account=tenant.chaster_account_id)
        chaster_parts = self._chaster_default(tenant, chat, wearer.id, core, now)
        if sender is not None and chaster_parts is not None:
            routes, typed, adapter = chaster_parts

            def _checkin_on_chaster(user_id: str, text: str, _r=routes, _a=adapter, _w=wearer.id):
                route = _r.get_route(user_id)
                if user_id != _w or route.channel.value != "chaster" or not route.chaster_conversation_id:
                    return None
                return _a.send_now(route.chaster_conversation_id, text)

            sender.chaster_send = _checkin_on_chaster
            sender.chaster_fallback = lambda user_id, text, _r=routes, _a=adapter, _w=wearer.id: (
                user_id == _w and (conversation := _r.get_reading_conversation(user_id)) is not None and _a.send_now(conversation, text))
        queue = dispatcher = None
        if s.notification_delivery_factory is not None:
            queue, dispatcher = self._notifications(path, core, cfg, wearer.id, tenant.discord_id, chaster_parts=chaster_parts)
        wiring = build_rules_and_execution(
            cfg, core, connections=connections, oauth_client=s.oauth_client, lock_client=s.lock_client, token_manager=tokens,
            clock=s.clock, check_in_sender=sender, check_in_complete=s.check_in_complete,
            keyholder_connections=s.keyholder_connections, keyholder_token_manager=s.keyholder_token_manager, halt_source=s.platform_halt,
            observation_source=source, telemetry_consent_target=TENANT_CONSENT_TARGET, telemetry_tenant_id=tenant.id, notifications=queue)
        wiring.wearer_unlocked = source.known_unlocked              # D159: no check-ins, and a paused day, while they wear no lock
        if wiring.check_ins is not None:
            wiring.check_ins.not_yet = self._check_ins_not_yet(tenant.id, core, source)
        if wiring.release_engine is not None:
            providers = providers + (ReleasePhaseContextProvider(get_phase=wiring.release_phase),)
        providers = providers + (IronContractContextProvider(is_locked=wiring.iron_contract.locked_for_context),)
        # D151 (owner, 2026-12-08: "Make sure that every feature is available for any user"): the owner's read-only context, over THIS
        # wearer's records: their paired lock as the keyholder sees it ("you're not literally locked") and today's tasks.
        from conversation_engine.context_providers.held_lock_provider import HeldLockContextProvider
        from conversation_engine.context_providers.obedience_today_provider import ObedienceTodayContextProvider
        from obedience.service import get_obedience_today
        from system.composition import window_config_from
        window = window_config_from(cfg)

        def todays_tasks(user_id, at, c=window):
            return get_obedience_today(core, user_id, c.local(at).date().isoformat(), lambda due: c.local(due).strftime("%H:%M"))

        # D161: a wearer who joined over Chaster has no connection of their own: the status tool would only tell the model to send them to
        # `chaster connect`. The keyholder's view of their lock is in the context above instead.
        by_keyholder = tenant.joined_over_chaster
        from system.self_report_wiring import last_release_reader, opening_reader
        read_opening = opening_reader(cfg, core)
        providers = providers + (HeldLockContextProvider(get_latest=source.get_latest, opening=read_opening, last_release=last_release_reader(cfg, core)),
                                 ObedienceTodayContextProvider(read=todays_tasks))
        from conversation_engine.context_providers.lines_owed_provider import LinesOwedContextProvider       # D243: owed lines, read-only
        from lines.service import get_lines_owed
        providers = providers + (LinesOwedContextProvider(read=lambda user_id, c=core: get_lines_owed(c, user_id)),)
        if wiring.check_ins is not None:
            from conversation_engine.context_providers.check_ins_provider import CheckInsTodayContextProvider      # D293
            providers = providers + (CheckInsTodayContextProvider(read=wiring.check_ins.today_text),)
        # D160: what they told the system about themselves and who gives the tasks (filled once the runtime below exists).
        from conversation_engine.context_providers.wearer_profile_provider import WearerProfileContextProvider
        about: dict = {}
        providers = providers + (WearerProfileContextProvider(read=lambda: about["words"].facts() if about.get("words") is not None else None),)

        with core.transaction() as tx:                                     # before the start below writes it: when this tenant last ran
            lease = tx.fetch_one("SELECT acquired_at FROM system_startup_lease WHERE id = 1")
        process_id = str(uuid.uuid4())
        on_system_startup(core, process_id, s.clock, wiring.rules_engine, wiring.supervision, release_task=wiring.release_task)

        coaching, conditioning, memory_provider, memory_sink = coaching_memory_parts(s.config, path, core)
        if memory_provider is not None:
            providers = providers + (memory_provider,)
        coach_dm = self._coach(cfg, core, wiring, task_runtime, task_catalog, coaching)       # slice 8 (Q9)
        if coach_dm is not None:
            from conversation_engine.context_providers.coach_provider import CoachContextProvider
            providers = providers + (CoachContextProvider(read=coach_dm.context),)
        tool_executor = None
        if getattr(s.config, "chaster_llm_tools_enabled", False) and tokens is not None and not by_keyholder:
            # Owner, 2026-11-17: the read-only `get_chaster_status` over THIS wearer's own Chaster connection, as the owner's.
            from chaster.llm_tools import ChasterToolExecutor
            tool_executor = ChasterToolExecutor(token_manager=tokens, lock_client=s.lock_client)
        engine = ConversationEngine(model=s.model, working_memory_reader=memory, working_memory_writer=memory,
                                    queue=SubjectConversationQueue(), providers=providers, tool_executor=tool_executor,
                                    structured_output=s.config.conversation_structured_output, structured_sink=memory_sink,
                                    runtime_sink=wiring.telemetry_buffer.record)
        exemptions, exemption_reply = self._exemptions(tenant, path, core, cfg, db, wearer.id, source)
        self._release_by_opening(exemptions, wiring, core, wearer.id)                # D159: before anything below reads the release
        if exemptions is not None:                                                    # D257: the photo check-in's picture first
            exemptions.photo_waiting = lambda uid, now, w=wiring: (getattr(w, "check_ins", None) is not None
                                                                           and uid == w.check_ins.user_id and w.check_ins.photo_waiting(now))
        service = ApplicationService(
            path, core=core, conversation_engine=engine, lock_state=lock_state, task_runtime=task_runtime, task_catalog=task_catalog,
            chaster_connections=connections, chaster_oauth_client=s.oauth_client, chaster_token_manager=tokens,
            check_in_listener=(wiring.check_ins.on_user_message if wiring.check_ins is not None else None),
            channel_service=chat[0] if chat else None, coaching_memory=coaching, conditioning=conditioning,
            telemetry=wiring.telemetry_store, research=wiring.research_preferences, iron_contract=wiring.iron_contract, vacation=wiring.vacation,
            exemption_reply=exemption_reply, coach=coach_dm)
        runtime = TenantRuntime(tenant_id=tenant.id, db_path=path, core=core, wearer_user_id=wearer.id, application_service=service,
                                wiring=wiring, process_id=process_id, clock=s.clock, notes=list(wiring.notes), lock_source=source)
        runtime.last_alive = parse_iso(lease["acquired_at"]) if lease is not None and lease["acquired_at"] else None
        self._answers(runtime, service, wiring, window, todays_tasks, coach_dm)          # D151
        from system.self_report_wiring import exemption_until_reader
        service.exemption_until = exemption_until_reader(cfg, core)                    # D219
        detectors = self._detectors(path, core, cfg, wearer.id, tokens, connections, wiring)
        if detectors is not None and detectors.signals is not None:
            from system.dm_actions import InfractionDm, discord_user_resolver as _resolver
            runtime.detectors = detectors
            service.explanations = detectors.signals
            detectors.signals.local = window.local
            runtime.dm_actions["infraction"] = InfractionDm(detectors.signals, resolve_user=_resolver(core), now=s.clock.now)
            if exemptions is not None:
                from infractions.wiring import overrun_signal
                exemptions.set_overrun_signal(overrun_signal(detectors.signals, trust_domain=cfg.hygiene_trust_domain or "hygiene"))

                def record_override(tx, row, now, signals=detectors.signals):       # D159: "Take it anyway" after a used appeal, as the owner's
                    domain = ((cfg.hygiene_trust_domain or "hygiene") if row.get("kind") == "hygiene"
                              else (getattr(cfg, "check_in_trust_domain", None) or "routine"))
                    return signals.record_override_in_transaction(
                        tx, user_id=row["user_id"], subject_id=row["id"], trust_domain=domain, now=now,
                        facts=f"Declined {row.get('kind') or 'exemption'} ({row.get('category') or 'extra hygiene'}) taken anyway at {now.isoformat()}.")

                exemptions.set_override_signal(record_override)
            runtime.notes.extend(detectors.notes)
            if detectors.hygiene is not None:
                from system.dm_actions import HygieneDm
                runtime.dm_actions["hygiene"] = HygieneDm(detectors.hygiene, resolve_user=_resolver(core), now=s.clock.now)
            # Parity 8 (work queue Q8): a confession takes the same deterministic path as the owner's (a hygiene confession is offered as
            # a self-report, with the same buttons; the model only adds its CONFESSION_NOTE tone).
            from system.self_report_wiring import just_released_reader, make_self_reports

            from system.self_report_wiring import opening_allows_coming

            def _released_now(now, rt=runtime, user=wearer.id):
                ex = getattr(rt, "exemptions", None)                # D196: not while the cage is off for an exemption
                return (ex is not None and opening_allows_coming(ex.in_force_kind(user))) or rt.wiring.known_unlocked(now)

            def _exemption_open(now, rt=runtime, user=wearer.id):
                ex = getattr(rt, "exemptions", None)
                return ex is not None and ex.in_force_kind(user) == "exemption"

            offer_self_report, confession_check = make_self_reports(
                detectors.signals, hygiene_domain=cfg.hygiene_trust_domain or "hygiene",
                routine_domain=getattr(cfg, "check_in_trust_domain", None) or "routine", released_now=_released_now,
                exemption_open=_exemption_open, just_released=just_released_reader(core, wearer.id))
            service.self_reports = offer_self_report
            service.confession_check = confession_check
        self._photo_check_ins(runtime, service, wiring, wearer.id, tokens, connections)
        self._switches(runtime, service, cfg, core, wiring)
        if coach_dm is not None:
            if wiring.check_ins is not None:
                wiring.check_ins.prompt_suffix = coach_dm.prompt_suffix
            self._proof_checks(tenant.id, runtime, service, cfg, core, coach_dm, wiring)
        if exemptions is not None and runtime.detectors is not None and runtime.detectors.signals is not None:
            # D151: G5 for every wearer: a health opening or health exemption is reviewed afterwards when a stored fact puts it in doubt.
            from trust_manager.repository import TrustManager
            honesty = getattr(cfg, "honesty_trust_domain", None) or "honesty"
            if TrustManager(path, core=core).get_domain_state(honesty) is not None:
                from zoneinfo import ZoneInfo
                from infractions.health_claims import claim_review_signal
                exemptions.raise_claim = claim_review_signal(runtime.detectors.signals, trust_domain=honesty, local_zone=ZoneInfo(cfg.app_timezone))
        if exemptions is not None:
            from system.dm_actions import ExemptionDm, discord_user_resolver
            runtime.exemptions = exemptions
            read_opening.chaster = exemptions.read_overdue_opening          # D291
            service.exemption_reason = lambda user_id, text, now, ex=exemptions: ex.give_reason(user_id, text, now) if ex.awaiting_reason(user_id) else None
            resolve = discord_user_resolver(core)
            runtime.dm_actions["exemption"] = ExemptionDm(exemptions, resolve_user=resolve, now=s.clock.now)
        self._lines(runtime, service, core, wiring, wearer.id, getattr(cfg, "check_in_trust_domain", None) or "routine")        # after the exemptions: owed lines hold an opening
        self._obedience(runtime, service, cfg, core)                  # after the spot checks and the detectors it needs
        self._temptations(runtime, cfg, core, wiring)                 # after obedience (their gear) and the switches
        self._recovery_paper_review(runtime, service, cfg, core, wiring, coach_dm)   # after the spot checks, lines and obedience
        self._release_and_relock(runtime, cfg, core, wiring, tokens, connections)   # after the lines and the obedience it reads
        self._morning_and_protocol(runtime, service, cfg, core, wiring)           # after the exemptions, switches and obedience
        if dispatcher is not None:
            from system.penalty_notices import penalty_notice_handlers
            runtime.notifications, runtime.penalty_notices = dispatcher, penalty_notice_handlers(wearer.id)
            dispatcher.voice = lambda n, svc=service, c=self._shared.clock: svc.in_her_words(n.user_id, n.text, c.now())    # D190
        if wiring.check_ins is not None:
            service.check_ins_today = wiring.check_ins.today_text             # D293
            wiring.check_ins.in_her_words = lambda text, now, svc=service, u=wearer.id: svc.in_her_words(u, text, now, question=True)   # D190
        if chat:
            chat[3]["service"] = service
            chat[3]["runtime"] = runtime
            runtime.chat_adapter, runtime.chat_poller = chat[1], chat[2]
        if tenant.joined_over_chaster:                                               # D275: the answers to the offer to continue on Discord
            from system.discord_move import DiscordMoveDm
            runtime.dm_actions["discord"] = DiscordMoveDm(self._registry, tenant.id, app_id=s.discord_app_id, now=s.clock.now)
        from system.wearer_next_steps import WearerNextSteps
        service.next_steps = WearerNextSteps(runtime, self._registry,                  # D157: what is still open, said by code
                                             tell_keyholder=self._teller(tenant.id) if s.notify_owner is not None else None)
        service.next_steps.now = s.clock.now
        if chat and (ledger := getattr(s.conversation_client, "ledger", None)) is not None:        # D306: he may have written to them himself
            chat[2].settles = f"wearer:{tenant.id}:lock_how"
            service.next_steps.written_by_hand = lambda r=chat[3]["routes"], w=wearer.id: max(
                (at for u, c in r.list_chaster_conversations() if u == w and (at := ledger.last(c)) is not None), default=None)
        runtime.extra_ticks.append(("lock pairing", self._pairing_notice(tenant.id, wearer.id, core)))
        if exemptions is not None and exemptions.opens_locks:
            runtime.extra_ticks.append(("ways out", self._ways_out_notice(tenant.id, wearer.id, core, exemptions)))
        about["words"] = runtime.own_words
        if recovered is not None:
            self._tell_recovered(core, wearer.id, recovered, service.next_steps() or "", now)
        self._everyday(runtime, service, core, window, exemptions)
        self._silence(runtime, service, core, window)
        self._first_tasks(runtime, core)
        self._days_out(runtime, core)
        service.lock_read_by_keyholder = by_keyholder
        service.held_lock_days = lambda now, src=source: (found[1] if (found := src.lock_days(now)) is not None else None)
        self._recover_own_words(runtime, core, db, tenant, now)
        self._ask_about_photos(runtime, core, tenant, now)
        self._tell_seal_check(core, wearer.id, tenant, now)
        self._recover_hours(runtime, core, db, tenant, now)
        self._read_again(runtime, core, db, tenant, now)
        self._new_kink_areas(runtime, core, db, tenant, now)
        self._listed_gear(runtime, core, db, tenant, now)
        self._lost_yes(runtime, core, db, now)
        self._offered_today(runtime, core, db, now)
        self._gear_yes(runtime, core, db, now)
        self._answer_again(runtime, core, now)
        if exemptions is not None:
            try:                                                        # D309: one the model answered in its place
                exemptions.count_missed(wearer.id, db.get_user_texts_since(now - timedelta(days=2)), now)
            except Exception:
                logger.exception("A release to count as the weekend's could not be looked for; they can say it again.")
        runtime.application_service.answer_later = True                 # D205: a message the model can't answer now is answered later, never "I can't"
        runtime.extra_ticks.append(("answer later", runtime.application_service.answer_later_now))
        from schedule_windows.windows import WindowKind, classify
        runtime.application_service.late_in_quiet = lambda at, w=window: classify(w, at) is WindowKind.QUIET     # D211
        runtime.application_service.late_clock = self._shared.clock.now
        self._gear_again(runtime, core, db, tenant, now)
        self._plan_fits(runtime, db, now)
        self._lock_setup(runtime, core, cfg, source, exemptions, wearer.id)
        if getattr(wiring, "daily", None) is not None and tenant.accepted_at is not None:
            wiring.daily.first_day = window.local(tenant.accepted_at).date()         # D157: never a day before they joined
        logger.info("Tenant %s is ready (%d note(s)).", tenant.id, len(runtime.notes))
        return runtime

    @staticmethod
    def _days_out(runtime, core: CoreDatabase) -> None:
        """D315 (owner, 2026-12-29): on a day they said beforehand they would be out, check-ins wait until they're back."""
        checks = runtime.wiring.check_ins
        if checks is None:
            return
        from supervision.day_out import DaysOut
        checks.days_out = DaysOut(core, runtime.wearer_user_id)
        if runtime.obedience is not None:
            runtime.obedience.day_out = checks.days_out.covers

    @staticmethod
    def _first_tasks(runtime, core: CoreDatabase) -> None:
        """D315 (owner, 2026-12-29): erotic tasks start switched off, and a wearer who never asked was never asked. Once locked they are, once."""
        day, wiring, wearer = getattr(runtime, "everyday", None), runtime.wiring, runtime.wearer_user_id
        if day is None or wiring.check_ins is None:
            return
        from infrastructure.database import apply_transition
        from messaging.typed_actions import has_open_options
        from notifications.queue import enqueue_in_transaction
        key, settled = "settings:first_tasks", []

        def tick(now) -> None:
            if settled:
                return
            with core.transaction() as tx:
                asked = tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None
                switch = tx.fetch_one("SELECT enabled, changed_at, (SELECT MIN(changed_at) FROM feature_switches WHERE user_id = ?) AS first FROM feature_switches "
                                      "WHERE user_id = ? AND feature = 'erotic_tasks'", (wearer, wearer))
            if asked or switch is None or switch["enabled"] or switch["changed_at"] > switch["first"]:       # asked, on, or switched by them
                settled.append(True)
                return
            if (wiring.check_ins.not_yet(now) or wiring.known_unlocked(now) or has_open_options(core, wearer, now)
                    or (wiring.vacation is not None and wiring.vacation.is_paused(wearer, now)) or (card := day.first_tasks()) is None):
                return
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", dedupe_key=key, text=card.text,
                                                                              actions=card.actions, now=now))

        runtime.extra_ticks.append(("first tasks", tick))

    def _silence(self, runtime, service, core: CoreDatabase, window) -> None:
        """D312 (owner, 2026-12-28): two days without a word: nothing more is asked of them and nothing counts until they write."""
        from silence.service import Silence
        wiring, wearer = runtime.wiring, runtime.wearer_user_id
        checks, signals = wiring.check_ins, getattr(runtime.detectors, "signals", None)
        silence = runtime.silence = service.silence = Silence(
            core, user_id=wearer, local=window.local, unlocked=wiring.known_unlocked, not_yet=checks.not_yet if checks is not None else lambda now: False,
            tell_owner=self._teller(runtime.tenant_id) if self._shared.notify_owner is not None else None)

        def quiet(now) -> bool:
            return silence.is_on(wearer, now)

        if wiring.vacation is not None:
            wiring.vacation.silence = silence                              # everything a vacation pauses
        if signals is not None:
            signals.on_hold = quiet
            silence.on_end = lambda since, now: signals.give_time_back(since=since, now=now)
        if runtime.lines is not None:
            runtime.lines.resting = quiet
        task = wiring.release_task
        if task is not None and getattr(task, "user_id", None) == wearer:                 # the lock stays closed
            busy = task.release_busy
            task.release_busy = lambda now: quiet(now) or (busy is not None and busy(now))

    def _check_ins_not_yet(self, tenant_id: str, core: CoreDatabase, source):
        """D303 (live, 2026-12-26: someone who had just joined got a morning report and two check-ins at the owner's hours, before a lock was
        connected, and three misses): the check-ins begin once a lock is connected and their time zone is known, or ZONE_WAIT after connecting."""
        def not_yet(now) -> bool:
            if source.never_connected():
                return True
            if WearerLocaleStore(core).get().timezone is not None:
                return False
            tenant = self._registry.get(tenant_id)
            return tenant is not None and tenant.pairing_confirmed_at is not None and now - tenant.pairing_confirmed_at < ZONE_WAIT

        return not_yet

    def _pairing_notice(self, tenant_id: str, user_id: str, core: CoreDatabase):
        """D158: a lock paired without the wearer's `confirm lock` is told to them once, with the two ways to stop it."""
        told: set[str] = set()

        def tick(now) -> bool:
            tenant = self._registry.get(tenant_id)
            if tenant is None or not tenant.lock_ready or tenant.lock_id in told:
                return False
            told.add(tenant.lock_id)
            if self._registry.get_pairing_actor(tenant_id) != "wearer_chaster_account":
                return False                                                        # they confirmed it themselves: they know
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            return bool(apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(
                tx, user_id=user_id, kind="lock_pairing", dedupe_key=f"lock_pairing:{tenant.lock_id}", now=now,
                text="Your lock is connected (you joined from the Chaster account that wears it); nothing to do. I'm its keyholder now: I may freeze "
                     "it and decide when it opens, within the rules you accepted. `halt` stops every lock action, `reject lock` disconnects it, and "
                     "Chaster's emergency unlock is always yours.")))

        return tick

    def _ways_out_notice(self, tenant_id: str, user_id: str, core: CoreDatabase, exemptions):
        """D159: once per wearer, when their lock is connected and may be acted on: how it opens, in one list."""
        done = [False]

        def tick(now) -> bool:
            if done[0]:
                return False
            tenant = self._registry.get(tenant_id)
            from chaster_execution.control import ExecutionControl
            if tenant is None or not tenant.lock_ready or ExecutionControl(core.db_path, core=core).is_halted():
                return False                                                        # while halted nothing opens: told once it can
            done[0] = True
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            text = self._ways_out(core, user_id, exemptions)
            return bool(apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(
                tx, user_id=user_id, kind="ways_out", dedupe_key=f"ways_out:{user_id}", now=now, text=text)))

        return tick

    @staticmethod
    def _ways_out(core: CoreDatabase, user_id: str, exemptions) -> str:
        from exemptions.service import get_partner_weekend
        from features.service import get_feature_on
        from system.wearer_ways_out import ways_out
        return ways_out(allowance=exemptions.get_allowance(), partner=exemptions.partner_possible, free_weekend=get_partner_weekend(core, user_id),
                        relock_rule=get_feature_on(core, user_id, "release_relock"))

    @staticmethod
    def _release_by_opening(exemptions, wiring, core: CoreDatabase, wearer_id: str) -> None:
        """D159 (owner, 2026-12-10): another wearer is let out "through using hygiene opening in chaster, not unlocking the whole lock of course -
        same as wear exemption". Their earned release opens the lock through the exemption service; the freeze and the lock stay, and the same
        relock check follows. Every gate of the release and the executor applies as before; only the last call differs."""
        task = wiring.release_task
        if exemptions is None or not exemptions.opens_locks or wiring.executor is None or task is None or task.user_id != wearer_id:
            return
        from chaster_execution.models import TransportOutcome, TransportResult
        from exemptions.service import RELEASE_HOURS
        from features.service import get_feature_on
        from system.release_notice import OPENING_PROMPT
        results = {"opened": TransportOutcome.OK, "halted": TransportOutcome.NOT_SENT, "unavailable": TransportOutcome.NOT_ELIGIBLE}

        def relock_rule() -> bool:
            return get_feature_on(core, wearer_id, "release_relock")

        def opener(release_id: str, now) -> TransportResult:
            outcome = exemptions.open_release(wearer_id, release_id, now, hours=RELEASE_HOURS if relock_rule() else 24)
            return TransportResult(outcome=results.get(outcome, TransportOutcome.UNKNOWN))

        wiring.executor.release_opener = opener
        exemptions.release_relock = relock_rule
        task.release_busy = lambda now: exemptions.in_force(wearer_id) is not None or not wiring.executor.release_allowed(now)
        task.release_outcome = exemptions.release_outcome
        if task.offers is not None:
            task.offers.busy = task.release_busy
        if task.notifier is not None:
            task.notifier.check_in_prompt = OPENING_PROMPT

    def _everyday(self, runtime, service, core: CoreDatabase, window, exemptions) -> None:
        """D161 (live, 2026-12-10): what this wearer asks for or mentions in ordinary words, over the commands they already have."""
        schedule, features = getattr(runtime, "schedule", None), runtime.features
        if schedule is None or features is None or schedule.alone is None:
            return
        from system.wearer_everyday import Everyday
        wearer = runtime.wearer_user_id
        day = runtime.everyday = Everyday(user_id=wearer, features=service.features_command, feature_on=lambda f: features.is_on(wearer, f), own=runtime.own_words,
                                          schedule=schedule, alone=schedule.alone, local=window.local, day_start=window.quiet_end,
                                          why_no_tasks=lambda: features.why_unavailable(wearer, "erotic_tasks"))
        day.set_tasks = lambda on, at: features.set(wearer, "erotic_tasks", on, at)
        day.release_status = service.release_status
        self._meaning(day, core, exemptions, wearer)
        if runtime.obedience is not None:
            from system.gear_talk import GearTalk, gear_meaning
            day.gear = GearTalk(user_id=wearer, obedience=runtime.obedience, meaning=gear_meaning(self._shared.model))
        self._seal(runtime, service, core, day)
        self._training_interview(runtime, core, day)
        if runtime.proof_checks is not None:
            day.photos = runtime.proof_checks.photos
            if runtime.kinks is not None:
                from obedience.service import without_photo
                runtime.kinks.shown = lambda text, photos=runtime.proof_checks.photos: text if photos() else without_photo(text)
            if runtime.own_words is not None:
                runtime.own_words.photos = runtime.proof_checks.photos
        checks, words = getattr(runtime.wiring, "check_ins", None), runtime.own_words

        def rules():
            from exemptions.service import get_partner_weekend
            from system.wearer_rules import RuleFacts
            minutes = int(checks._response_timeout().total_seconds() // 60) if checks is not None else 60
            relock = features.is_on(wearer, "release_relock")
            weekend = exemptions is not None and exemptions.partner_possible and get_partner_weekend(core, wearer)
            return RuleFacts(quiet=f"{window.quiet_start:%H:%M} and {window.quiet_end:%H:%M}", answer_minutes=minutes, release_hours=2 if relock else 24,
                             tasks=words.about_tasks() if words is not None else "Tasks come from me.", photos=day.photos(),
                             hygiene=exemptions.get_allowance() if exemptions is not None else None, partner_weekend=weekend)

        day.rules = rules
        from messaging.typed_actions import TypedActions
        day.forget_options = lambda card, typed=TypedActions(core): typed.withdraw(wearer, card)          # D198
        from system.dm_actions import ObedienceDm, discord_user_resolver
        runtime.dm_actions["wearer"] = ObedienceDm(day, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        day.obedience, day.exemptions = runtime.obedience, exemptions
        day.signals = getattr(runtime.detectors, "signals", None)
        service.features_command, service.stop_word, service.everyday, service.noticed = day.command, day.stop_word, day.answer, day.notice
        if runtime.obedience is not None:
            schedule.alone.changed = runtime.obedience.replan_today
        if runtime.own_words is not None:
            def alone_today(clock=self._shared.clock, hours=schedule.alone.hours):
                today = hours.get(window.local(clock.now()).date())
                return f"from {today[0]:%H:%M} to {today[1]:%H:%M}" if today is not None else None

            runtime.own_words.alone = alone_today

    def _seal(self, runtime, service, core: CoreDatabase, day) -> None:
        """D168 (owner, 2026-12-10): the numbered seal on a backup key, checked from a photo when the wearer wants it."""
        from system.seal_check import NOT_MINE, READ_PROMPT, READ_SCHEMA, SealCheck
        from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL, ollama_reader
        s = self._shared

        day.seal = service.seal_check = SealCheck(core, user_id=runtime.wearer_user_id, tell_keyholder=self._teller(runtime.tenant_id),
                                                  read=ollama_reader(s.config.ollama_host, SLEEP_PHOTO_MODEL, prompt=READ_PROMPT, schema=READ_SCHEMA))
        service.unread_picture = NOT_MINE

    def _teller(self, tenant_id: str):
        """(key, text) -> a line for the person with the keyholder account, with the wearer's name in front."""
        def tell(key: str, text: str) -> None:
            if self._shared.notify_owner is not None:
                tenant = self._registry.get(tenant_id)
                self._shared.notify_owner(f"{tenant_id}:{key}", f"{tenant.display_name if tenant is not None else 'A wearer'}: {text}")

        return tell

    def _training_interview(self, runtime, core: CoreDatabase, day) -> None:
        """D170 (owner, 2026-12-10): what their training plan needs to know, asked by the bot in ordinary words."""
        custom, obedience, kinks = runtime.custom_tasks, runtime.obedience, runtime.kinks
        if custom is None:
            return
        day.custom = custom                                   # D172: their answer to the plan, in words or with a button
        day.start_workouts = lambda at: runtime.features.set(runtime.wearer_user_id, "workouts", True, at)
        custom.photos = lambda: runtime.proof_checks is None or runtime.proof_checks.photos()
        from messaging.typed_actions import get_last_choice
        day.last_choice = lambda prefix: get_last_choice(core, runtime.wearer_user_id, prefix)
        runtime.extra_ticks.append(("training plan answer", day.finish_plan_answer))
        try:                                                 # D177: one written before the owner's rule and still waiting for the end of the night
            drop_lead_while_waiting(core, "Your answer to the training plan got stuck on my side. That was my mistake, and it counts now. ")
        except Exception:
            log_fallback(logger, "A waiting notice could not be reworded; it goes out as it is.")
        if obedience is None or kinks is None:
            return
        from custom_tasks.training_interview import PROMPT, TrainingInterview
        from kinks.service import get_kink_profile
        from obedience.service import GYM
        model, wearer, meaning = self._shared.model, runtime.wearer_user_id, None
        if model is not None:
            from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole

            def meaning(text: str) -> str | None:
                return model.generate(request=ModelGenerationRequest(
                    messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=PROMPT), ModelMessage(role=ModelMessageRole.USER, content=text)),
                    max_output_characters=20, deterministic=True))

        day.interview = TrainingInterview(core, user_id=wearer, gym=lambda: [obedience.gear_name(g) for g in sorted(obedience.owned_gear() & GYM)],
                                          wanted=lambda: get_kink_profile(core, wearer).get("exercise") in ("love", "like"), has_plan=custom.has_plan,
                                          meaning=meaning, tell_keyholder=self._teller(runtime.tenant_id))
        runtime.extra_ticks.append(("training interview", day.interview.ask_tick))

    @staticmethod
    def _tell_seal_check(core: CoreDatabase, wearer: str, tenant, now) -> None:
        """D168, once, to a wearer who joined before it existed; the help answer names it for everybody. Never raises."""
        from system.seal_check import ABOUT_SEAL, SEAL_CHECK_SINCE
        if tenant.accepted_at is None or not tenant.accepted_at < SEAL_CHECK_SINCE <= now:
            return
        try:
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", dedupe_key="settings:seal_check:once", text=ABOUT_SEAL, now=now))
        except Exception:
            logger.exception("The seal check could not be told; asking about it still works.")

    def _meaning(self, day, core: CoreDatabase, exemptions, wearer: str) -> None:
        """D164: for a wording no reader knows, the local model names what it may ask for; the wearer is asked before anything happens."""
        s = self._shared
        if s.model is not None:
            from system.wearer_intent import intent_reader
            day.meaning = intent_reader(s.model)
        if exemptions is not None and exemptions.opens_locks:
            from application.models import OutgoingMessage
            day.let_out = lambda _now: OutgoingMessage(text=self._ways_out(core, wearer, exemptions))

    @staticmethod
    def _tell_no_photos(core: CoreDatabase, wearer: str, now) -> None:
        """D162, once: the owner switched the photos off after this wearer switched erotic tasks on, so the last thing they read is out of date."""
        from datetime import timedelta
        from infrastructure.database import apply_transition
        from notifications.queue import enqueue_in_transaction
        from system.wearer_everyday import NO_PHOTOS_NOW
        try:
            with core.transaction() as tx:
                row = tx.fetch_one("SELECT p.changed_at FROM task_photos p JOIN feature_switches f ON f.user_id = p.user_id AND f.feature = 'erotic_tasks' "
                                   "WHERE p.user_id = ? AND p.is_on = 0 AND f.enabled = 1 AND f.changed_at < p.changed_at", (wearer,))
            if row is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", text=NO_PHOTOS_NOW,
                                                                                  dedupe_key=f"settings:no_photos:{row['changed_at']}", now=now + timedelta(seconds=1)))
        except Exception:
            logger.exception("The wearer could not be told that their tasks need no photo any more; it is tried at the next start.")

    @staticmethod
    def _ask_about_photos(runtime, core: CoreDatabase, tenant, now) -> None:
        """D161, once: a wearer who switched erotic tasks on before the question about the photos existed is asked it now. Until they say yes the
        tasks are off: nobody's photo is shown to others on a yes that did not name it. Never raises."""
        from system.wearer_everyday import HOURS_FIXED_AT
        day, features, wearer = getattr(runtime, "everyday", None), runtime.features, runtime.wearer_user_id
        if day is not None and not day.photos():
            TenantFactory._tell_no_photos(core, wearer, now)
            return
        if day is None or tenant.accepted_at is None or tenant.accepted_at >= HOURS_FIXED_AT or not features.is_on(wearer, "erotic_tasks"):
            return
        try:
            from datetime import timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            key = "settings:photos"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
            features.set(wearer, "erotic_tasks", False, now)
            card = day.ask_about_photos("You're ready for your tasks, and I should have told you this before: ")
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", dedupe_key=key, text=card.text,
                                                                              actions=card.actions, now=now + timedelta(seconds=1)))
        except Exception:
            logger.exception("The question about the task photos could not be asked; erotic tasks stay off until it is.")

    @staticmethod
    def _lost_yes(runtime, core: CoreDatabase, db, now) -> None:
        """Live, 2026-12-20/21: a new wearer said yes to "Do you want your erotic tasks to start?" twice, and both were lost. Owner, 2026-12-21:
        "don't message him for confirmation again; he already agreed". Once per yes, within 3 days and while it still applies: done, and
        they are told the result. Never raises."""
        day = getattr(runtime, "everyday", None)
        if day is None:
            return
        try:
            from datetime import timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            from system.wearer_everyday import MEANT
            messages = db.get_messages_between(now - timedelta(days=3), now)
            label = day.lost_yes(messages)
            if label is None:
                return
            asked = max(str(at) for at, role, text in messages if role == "assistant" and text.strip() == MEANT[label][0])
            key = f"settings:lost_yes_done:{label}"
            feature = "erotic_tasks" if label == "TASKS_ON" else "workouts"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
                changed = tx.fetch_one("SELECT changed_at FROM feature_switches WHERE user_id = ? AND feature = ?", (runtime.wearer_user_id, feature))
            if changed is not None and str(changed["changed_at"])[:19].replace("T", " ") > asked[:19].replace("T", " "):
                return                                              # switched since: what they chose last stands
            said = day.apply_lost(label, now)
            if said is not None:
                text, actions = getattr(said, "text", said), tuple(getattr(said, "actions", ()) or ())
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings",
                                                                                  dedupe_key=key, text=text, actions=actions, now=now))
        except Exception:
            logger.exception("A lost yes could not be applied; the wearer can say it again.")

    @staticmethod
    def _offered_today(runtime, core: CoreDatabase, db, now) -> None:
        """D311: an offer of time for a task from the last hours that nothing acted on. Safe to repeat: with a task planned nothing happens. Never raises."""
        day = getattr(runtime, "everyday", None)
        if day is None:
            return
        try:
            from datetime import datetime, timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            for at, text in reversed(list(db.get_user_messages_between(now - timedelta(hours=10), now))):
                said = day.offered(text, now, at=at if isinstance(at, datetime) else datetime.fromisoformat(str(at).replace("Z", "+00:00")))
                if said is not None:
                    apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings",
                                                                                      dedupe_key=f"settings:offered:{now.date().isoformat()}", text=said.strip("()"), now=now))
                    return
        except Exception:
            logger.exception("An offer of time for a task could not be taken up; the wearer can ask for a task.")

    @staticmethod
    def _gear_yes(runtime, core: CoreDatabase, db, now) -> None:
        """Live, 2026-12-21: "yes add that to the gear" answered the gear list question after a restart had closed it, and nothing was saved.
        With no gear saved, a yes naming the gear within 2 days of that question saves the list, once; they are told what was added. Never raises."""
        day, obedience = getattr(runtime, "everyday", None), getattr(runtime, "obedience", None)
        gear = getattr(day, "gear", None) if day is not None else None
        if gear is None or obedience is None:
            return
        try:
            from datetime import datetime, timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            from system.gear_talk import _a_list, _folded, mentioned, says_no, says_yes
            if obedience.owned_gear():
                return
            key = "settings:gear_yes"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
                row = tx.fetch_one("SELECT created_at FROM notifications WHERE dedupe_key = 'settings:listed_gear' AND status = 'delivered'")
            if row is None:
                return
            asked_at = datetime.fromisoformat(str(row["created_at"]).replace("Z", "+00:00"))
            after = [t for _at, t in db.get_user_messages_between(asked_at, min(now, asked_at + timedelta(days=2)))]
            said = next((t for t in after if "gear" in _folded(t) and (says_yes(t) or says_no(t))), None)
            if said is None or says_no(said):
                return
            listed = next((t for _at, t in reversed(list(db.get_user_messages_between(asked_at - timedelta(days=7), asked_at)))
                           if _a_list(t, mentioned(t))), None)
            asked = gear.notice(runtime.wearer_user_id, listed, now) if listed is not None else None
            if asked is None:
                return
            card = asked.actions[0].action_id.split(":", 2)[2]
            reply = gear.press(user_id=runtime.wearer_user_id, row_id=card, action="gear_yes", now=now)
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings",
                                                                              dedupe_key=key, text=reply, now=now))
        except Exception:
            logger.exception("A yes to the gear list could not be applied; the wearer can say it again.")

    @staticmethod
    def _listed_gear(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """Live, 2026-12-20: a new wearer listed their gear in one message and nothing was saved (a bare list read as nobody's). With no gear
        saved yet, the newest such list from the last 7 days is put to them as the usual yes/no question, once. Never raises."""
        day, obedience = getattr(runtime, "everyday", None), getattr(runtime, "obedience", None)
        gear = getattr(day, "gear", None) if day is not None else None
        if gear is None or obedience is None or tenant.accepted_at is None:
            return
        try:
            from datetime import timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            from system.gear_talk import _a_list, mentioned
            if obedience.owned_gear():
                return
            key = "settings:listed_gear"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
            for _at, text in reversed(list(db.get_user_messages_between(now - timedelta(days=7), now))):
                if not _a_list(text, mentioned(text)):
                    continue
                asked = gear.notice(runtime.wearer_user_id, text, now)
                if asked is not None:
                    apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(
                        tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key, now=now,
                        text="You listed your gear earlier and I hadn't saved it. " + asked.text, actions=asked.actions))
                return
        except Exception:
            logger.exception("A gear list the wearer sent before could not be put to them; they can send it again.")

    @staticmethod
    def _new_kink_areas(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """Owner, 2026-12-20 (a new wearer loved "gagging" before it was an area): their own `kinks <level> ...` lines are read again for areas
        they haven't rated, whenever a build finds one; they are told what was added. Prose is not read here. Never raises."""
        kinks = getattr(runtime, "kinks", None)
        if kinks is None or tenant.accepted_at is None:
            return
        try:
            from infrastructure.database import apply_transition
            from kinks.catalogue import AREAS
            from datetime import timedelta
            from notifications.queue import enqueue_in_transaction
            if all(a in kinks.levels() for a in AREAS):
                return
            added: list[str] = []
            for _at, text in db.get_user_messages_between(tenant.accepted_at - timedelta(days=1), now):
                added += [a for a in kinks.rate_new(text, now) if a not in added]
            if not added:
                return
            levels = kinks.levels()
            text = ("Your kink profile has a new area, set from what you told me: "
                    + ", ".join(f"{AREAS[a][0]} ({levels[a]})" for a in added) + ". `kinks` shows and changes it.")
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings",
                                                                              dedupe_key="settings:new_areas:" + ",".join(added), text=text, now=now))
        except Exception:
            logger.exception("New kink areas could not be read from the wearer's earlier lines; they can rate them themselves.")

    @staticmethod
    def _read_again(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """D163 (owner, 2026-12-10: "From the messages he sent, personalise his lock and tasks"), once: what they wrote before this version, read for
        the new areas and their home gym, and told. Never raises."""
        from system.wearer_own_words import LOOK_BACK
        day = getattr(runtime, "everyday", None)
        from system.wearer_everyday import HOURS_FIXED_AT
        if day is None or tenant.accepted_at is None or tenant.accepted_at >= HOURS_FIXED_AT or now >= HOURS_FIXED_AT + LOOK_BACK:
            return
        try:
            from datetime import timedelta
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            key = "settings:read_again"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
            text = day.read_again(db.get_user_messages_between(tenant.accepted_at, min(now, HOURS_FIXED_AT)), now)
            if text is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key,
                                                                                  text=text, now=now + timedelta(seconds=2)))
        except Exception:
            logger.exception("What the wearer had written could not be read again; their tasks stay as they were.")

    @staticmethod
    def _answer_again(runtime, core: CoreDatabase, now) -> None:
        """D198, once: a question about the hygiene opening or the release that an older version answered wrongly gets its answer. D204: a second
        round, for "are my tasks in Chaster?". Never raises."""
        from system.wearer_rules import CHASTER_TASKS_FIXED_AT, HOW_OFTEN_FIXED_AT, RULES_FIXED_AT
        for fixed_at, key, topics in ((RULES_FIXED_AT, "settings:rules_again", ("release", "hygiene")),
                                      (CHASTER_TASKS_FIXED_AT, "settings:rules_again:d204", ("chaster_tasks",)),
                                      (HOW_OFTEN_FIXED_AT, "settings:rules_again:d309", ("release",))):
            TenantFactory._answer_round(runtime, core, now, fixed_at, key, topics)

    @staticmethod
    def _answer_round(runtime, core: CoreDatabase, now, fixed_at, key: str, topics: tuple[str, ...]) -> None:
        from system.wearer_rules import ANSWER_AGAIN_FOR, answers_again
        RULES_FIXED_AT = fixed_at
        day = getattr(runtime, "everyday", None)
        if day is None or day.rules is None or now >= RULES_FIXED_AT + ANSWER_AGAIN_FOR:
            return
        try:
            from datetime import timedelta
            from infrastructure.database import apply_transition
            from infrastructure.decision_log import decision
            from infrastructure.time_format import iso as _iso_utc
            from notifications.queue import enqueue_in_transaction
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
                rows = [(r["created_at"], r["role"], r["content"] or "") for r in tx.fetch_all(
                    "SELECT created_at, role, content FROM conversation_messages WHERE created_at >= ? ORDER BY created_at, role DESC",
                    (_iso_utc(RULES_FIXED_AT - ANSWER_AGAIN_FOR),))]
            cut = _iso_utc(RULES_FIXED_AT)
            first = next((i for i, row in enumerate(rows) if row[1] == "user" and row[0] >= cut), len(rows))
            text = answers_again(rows[:first] + [row for row in rows[first:] if row[1] == "assistant"][:1], day.rules(), topics)
            if text is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key,
                                                                                  text=text, now=now + timedelta(seconds=3)))
                decision("settings", "A question an older version answered wrongly was answered again (D198).")
        except Exception:
            logger.exception("Earlier questions could not be answered again; they stay as they were.")

    @staticmethod
    def _tell_partner_weekend(core: CoreDatabase, wearer: str, now, *, alone: bool) -> None:
        """D166, D167, once: their free release each weekend and, when their lock is set for it (`alone`), that they can open it without the bot. Never raises."""
        try:
            from exemptions.service import WEEKEND_HOURS, get_partner_weekend
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            if not get_partner_weekend(core, wearer):
                return
            text = (f"Your time with your partner, as agreed: once a weekend, on Saturday or Sunday, you get a free release of {WEEKEND_HOURS} hours. You don't have to plan it: "
                    "tell me when it's time, for example \"partner release\" or \"open me for my partner\", press the button, and your lock opens through Chaster's hygiene opening. "
                    "Relock there when you're done. Friday evening doesn't count any more, and another one the same weekend costs a release token.")
            if alone:
                text += ("\nI'm not always online. If I don't answer on the weekend, open it without me: in Chaster, on your lock, with the hygiene opening. From Saturday 00:00 your time "
                         f"it works by itself, for {WEEKEND_HOURS} hours, and I count it as your free release when I'm back. You don't have to explain it.")
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", dedupe_key="settings:partner_weekend:once", text=text, now=now))
        except Exception:
            logger.exception("The new partner weekend could not be told; `ways out` shows it.")

    @staticmethod
    def _plan_fits(runtime, db, now) -> None:
        """D180: what they said about their equipment since their plan began, before this was read (or while a pass failed). Silent: it is what they asked for.
        Never raises."""
        day = getattr(runtime, "everyday", None)
        try:
            since = day.custom.plan_in_force_since() if day is not None and day.custom is not None else None
            if since is not None:
                for _at, text in db.get_user_messages_between(since, now):
                    if day.fit_plan(text, now):
                        break
        except Exception:
            logger.exception("What the wearer said about their equipment could not be read again; the plan stays as it was.")

    @staticmethod
    def _gear_again(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """D165, once: gear they had sent with `gear add` and that was refused is saved and told. Never raises."""
        from system.wearer_own_words import LOOK_BACK
        from system.wearer_everyday import HOURS_FIXED_AT
        day = getattr(runtime, "everyday", None)
        if day is None or tenant.accepted_at is None or tenant.accepted_at >= HOURS_FIXED_AT or now >= HOURS_FIXED_AT + LOOK_BACK:
            return
        try:
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            key = "settings:gear_again"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
                known = {r["gear"] for r in tx.fetch_all("SELECT gear FROM obedience_gear WHERE user_id = ?", (runtime.wearer_user_id,))}
            text = day.gear_again(db.get_user_messages_between(tenant.accepted_at, min(now, HOURS_FIXED_AT)), known, now)
            if text is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key,
                                                                                  text=text, now=now))
        except Exception:
            logger.exception("Gear the wearer had sent could not be read again; they can mention it any time.")

    LOCK_SETUP_EVERY_SECONDS = 900

    def _lock_setup(self, runtime, core: CoreDatabase, cfg, source, exemptions, wearer: str) -> None:
        """D163: keeps their paired lock set up for them: only the keyholder gives tasks and, without photos (D162), no verification pictures and no
        community vote. Told to them once per lock, after Chaster shows it."""
        s = self._shared
        if source is None or s.keyholder_token_manager is None or s.lock_client is None:
            return
        from notifications.queue import enqueue_in_transaction
        from infrastructure.database import apply_transition
        from system.composition import build_wearer_lock_guard
        photos = runtime.proof_checks.photos if runtime.proof_checks is not None else (lambda: True)

        def tell(lock_id: str, at) -> None:
            asks = photos()                                              # read before the write below: both need the database for themselves
            said = "Your lock is set up for you now: only I give tasks" + ("." if asks else ", there are no verification pictures, and nothing on it is shown to other "
                                                                          "Chaster users for a vote.")
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=wearer, kind="settings", text=said, now=at,
                                                                              dedupe_key=f"lock_setup:{lock_id}:{int(asks)}"))

        opening = None
        if exemptions is not None and exemptions.partner_possible:
            from exemptions.self_opening import own_opening, wanted_settings
            from exemptions.service import WEEKEND_HOURS

            def opening(extension, at):
                """D167: on the weekend they may open the lock themselves; None (the lock stays as it is) without the owner's switch."""
                opens_at, lock_id = exemptions.weekend_opens_at(wearer, at), source.held_lock_id()
                if opens_at is None or lock_id is None:
                    return None
                opened = own_opening(extension, opens_at=opens_at, last_opening=exemptions.last_opening(lock_id))
                if opened is not None and exemptions.adopt_self_opening(wearer, lock_id, opened, at):           # D174: also when the PC was off meanwhile
                    opens_at = exemptions.weekend_opens_at(wearer, at)
                return wanted_settings(extension, now=at, opens_at=opens_at, hours=WEEKEND_HOURS, last_opening=exemptions.last_opening(lock_id))

            hygiene = getattr(getattr(runtime, "detectors", None), "hygiene", None)
            if hygiene is not None:
                hygiene.agreed = lambda lock_id, opened, at: exemptions.adopt_self_opening(wearer, lock_id, opened, at)

        guard = build_wearer_lock_guard(cfg, core, token_manager=s.keyholder_token_manager, lock_client=s.lock_client, lock_of=source.held_lock_id, photos=photos,
                                        busy=lambda: exemptions is not None and exemptions.in_force(wearer) is not None, notify=None,
                                        halt_source=s.platform_halt, clock=s.clock, opening=opening)
        if guard is None:
            return
        last: list = [None]
        weekend_told = [False]

        def tick(at) -> None:
            if last[0] is not None and (at - last[0]).total_seconds() < self.LOCK_SETUP_EVERY_SECONDS:
                return
            last[0] = at
            problems = guard.run(at)
            for problem in problems:
                logger.warning("Their lock could not be set up for them yet: %s", problem)
            lock_id = source.held_lock_id()
            if not problems and lock_id is not None and guard.has_corrected(lock_id):
                tell(lock_id, at)                                        # queued once per lock; also after a pass that could not queue it
            if lock_id is not None and opening is not None and not weekend_told[0] and exemptions.in_force(wearer) is None:
                alone = guard.holds(lock_id, at)
                if alone or problems:                                    # halted: nothing is said until the lock is set for it
                    weekend_told[0] = True
                    self._tell_partner_weekend(core, wearer, at, alone=alone)

        runtime.extra_ticks.append(("lock setup", tick))

    @staticmethod
    def _recover_hours(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """D161, once: the hours they had already mentioned (alone, at work) are saved and told, with the question for the rest of the week."""
        from system.wearer_own_words import LOOK_BACK
        from system.wearer_everyday import HOURS_FIXED_AT
        if (getattr(runtime, "everyday", None) is None or tenant.accepted_at is None or tenant.accepted_at >= HOURS_FIXED_AT
                or now >= HOURS_FIXED_AT + LOOK_BACK):
            return
        try:
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            key = "settings:hours"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
            text = runtime.everyday.recover(db.get_user_messages_between(tenant.accepted_at, min(now, HOURS_FIXED_AT)), now)
            if text is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key,
                                                                                  text=text, now=now))
        except Exception:
            logger.exception("The hours the wearer had mentioned could not be recovered; they can say them again.")

    @staticmethod
    def _recover_own_words(runtime, core: CoreDatabase, db, tenant, now) -> None:
        """D160, once: what an older version missed (a gear list, kinks in sentences, "who sets the tasks?") is saved and told. Never raises."""
        from system.wearer_own_words import FIXED_AT, LOOK_BACK
        if runtime.own_words is None or tenant.accepted_at is None or tenant.accepted_at >= FIXED_AT or now >= FIXED_AT + LOOK_BACK:
            return
        try:
            from infrastructure.database import apply_transition
            from notifications.queue import enqueue_in_transaction
            from system.wearer_settings_text import split_settings
            key = "settings:own_words"
            with core.transaction() as tx:
                if tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = ?", (key,)) is not None:
                    return
            missed = [(at, text) for at, text in db.get_user_messages_between(tenant.accepted_at, min(now, FIXED_AT)) if not split_settings(text)[0]]
            text = runtime.own_words.recover(missed, now)
            if text is not None:
                apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=runtime.wearer_user_id, kind="settings", dedupe_key=key,
                                                                                  text=text, now=now))
        except Exception:
            logger.exception("What the wearer had said about themselves could not be recovered; they can say it again.")

    @staticmethod
    def _tell_recovered(core: CoreDatabase, user_id: str, text: str, steps: str, now) -> None:
        from infrastructure.database import apply_transition
        from notifications.queue import enqueue_in_transaction
        try:
            apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=user_id, kind="settings", dedupe_key="settings:recovered",
                                                                              text=f"{text}\n\n{steps}".strip(), now=now))
        except Exception:
            logger.exception("The wearer could not be told which settings were recovered.")

    # ------------------------------------------------------------------ D151: the owner's answers and passes, for every wearer

    def _answers(self, runtime, service, wiring, window, todays_tasks, coach_dm) -> None:
        """D151 (owner, 2026-12-08: "Make sure that every feature is available for any user"), over THIS wearer's database:
        - "what is the task today?" from their own records;
        - their paired lock as the keyholder sees it, read when they ask about the lock;
        - "what is holding my release?" from their own release engine's vetoes (Proposal A);
        - the coach's "Done?" question at the end of a commitment's time (a commitment they made was never asked about: a bug)."""
        service.todays_tasks = todays_tasks
        source = runtime.lock_source
        if source is not None:
            service.held_lock = source.get_latest
            service.held_lock_clock = lambda at, c=window: c.local(at).strftime("%d %b %H:%M")
        rt = getattr(wiring, "release_task", None)
        if rt is not None and getattr(wiring, "supervision", None) is not None and hasattr(rt, "holds"):
            from exemptions.service import get_partner_weekend
            from system.release_status import ReleaseStatus
            service.release_status = ReleaseStatus(
                user_id=rt.user_id, opens_weekend=lambda c=runtime.core, u=rt.user_id: get_partner_weekend(c, u), holds=rt.holds, supervision_domains=wiring.supervision.get_active_domains,
                supervision_end=wiring.supervision.get_estimated_end, window_config=window,
                photo_mode=lambda w=wiring: getattr(w, "check_ins", None) is not None and w.check_ins.photos_on()).answer
        if rt is not None and getattr(rt, "offers", None) is not None:          # D279: they start a due release themselves
            from system.dm_actions import ObedienceDm, discord_user_resolver
            service.release_status = rt.offers.in_words(service.release_status)
            runtime.dm_actions["release"] = ObedienceDm(rt.offers, resolve_user=discord_user_resolver(runtime.core), now=self._shared.clock.now)
        if coach_dm is not None:
            runtime.extra_ticks.append(("commitment questions", coach_dm.queue_asks))

    def _self_care(self, runtime, service, core: CoreDatabase, window) -> None:
        """D285 (owner, 2026-12-23: "needs your intervention less"): misses the bot caused, replies that deny the records."""
        from lines.service import get_lines_owed
        from system.fact_check import FactCheck
        from system.own_fault import wire_own_fault
        wearer = runtime.wearer_user_id
        fault = wire_own_fault(core, user_id=wearer, local=window.local, off_counts=True, check_ins=runtime.wiring.check_ins, obedience=runtime.obedience,
                       signals=getattr(runtime.detectors, "signals", None))
        if service.todays_tasks is not None:
            facts = FactCheck(core, user_id=wearer, local=window.local, tasks=service.todays_tasks, lines=lambda user, c=core: get_lines_owed(c, user))
            service.fact_check = facts.check
            runtime.extra_ticks.append(("corrections", facts.correct_sent))
        if getattr(runtime, "lines", None) is not None:
            runtime.extra_ticks.append(("lines they said were written", runtime.lines.answer_missed_claim))          # D296
        from system.self_check import SelfCheck                            # D286
        runtime.extra_ticks.append(("self-check", SelfCheck(
            core, user_id=wearer, local=window.local, own_fault=fault, obedience=runtime.obedience,
            tell_owner=self._teller(runtime.tenant_id)).tick))

    def _conversation_starter(self, runtime, service, core: CoreDatabase, window) -> None:
        """D188 (owner, 2026-12-12): the keyholder writes first once a day in their free time, behind their `chats` switch."""
        try:
            from features.service import get_feature_on
            from system.conversation_starter import ConversationStarter
            wearer = runtime.wearer_user_id
            from system.protocol_wiring import window_left_hours_for
            vacation, window_left = getattr(runtime.wiring, "vacation", None), window_left_hours_for(core)
            starter = ConversationStarter(core, user_id=wearer, window_config=window, write_first=lambda now: service.write_first(wearer, now),
                                          enabled=lambda: get_feature_on(core, wearer, "chats"),
                                          # in a Penalty Window she is businesslike, so no small talk
                                          paused=lambda now: (vacation is not None and vacation.is_paused(wearer, now)) or window_left(now) is not None)
        except Exception:
            logger.exception("Tenant %s: the keyholder writing first could not be set up; NOT active.", runtime.tenant_id)
            return
        runtime.extra_ticks.append(("writing first", starter.tick))

    def _sleep_score(self, runtime, service, core: CoreDatabase, window) -> None:
        """D151: the morning Sleep Score screenshot (owner's since 2026-12-03, D141) for THIS wearer, behind their `sleep score` switch, which
        starts off. A night of 70+ adds to their next token through their own daily evaluation; a short night eases their own training plan."""
        try:
            from features.service import get_feature_on
            from health_data.service import HealthData
            from health_data.sleep_photo import SleepPhoto
            from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL, ollama_reader
            wearer = runtime.wearer_user_id
            today = lambda now, c=window: c.local(now).date()
            health = HealthData(core, user_id=wearer, local_date=today)
            training = getattr(runtime.obedience, "training", None) if runtime.obedience is not None else None
            if training is not None:
                training.short_night = health.short_night
            sleep_photo = SleepPhoto(core, health, read=ollama_reader(self._shared.config.ollama_host, SLEEP_PHOTO_MODEL), today=today,
                                     local=window.local, enabled=lambda: get_feature_on(core, wearer, "sleep_score"))
        except Exception:
            logger.exception("Tenant %s: the Sleep Score screenshot could not be set up; NOT active.", runtime.tenant_id)
            return
        service.sleep_photo = sleep_photo
        runtime.extra_ticks.append(("sleep score", sleep_photo.ask_tick))

    # ------------------------------------------------------------------ parity 10: feature switches and the 24-hour switch-off wait

    # Leak audit (2026-11-17): the owner's training plan and temptation text are his own (his rack, weights, schedule, his Deep Diver), so
    # another wearer never gets them. Owner, 2026-11-17 ("make everything including workouts and temptations available - of course after
    # setting up"): `workouts on` waits for their own approved plan and `temptations on` for their own approved temptation
    # (custom_tasks/, wired in `_obedience`); these texts stand only until then.
    UNAVAILABLE = {"workouts": "Workouts aren't available for you yet: the training plan is set up per wearer and yours doesn't exist yet.",
                   "temptations": "Temptations aren't available for you yet."}

    def _switches(self, runtime, service, cfg, core: CoreDatabase, wiring) -> None:
        """Owner, 2026-11-16 (multi-wearer first): the wearer's own `features` switches and G3's wait (photo check-ins, conditioning, the
        weekly review and every feature switch-off wait 24 hours while locked, then are asked about), over THIS tenant's database."""
        from features.service import FEATURES, Features
        from opt_outs.service import SWITCHES, OptOuts
        from system.coach_dm import goal_targets_frozen
        from system.composition import window_config_from
        from system.dm_actions import OptOutDm, discord_user_resolver
        window = window_config_from(cfg)
        features = Features(core)
        features.unavailable = dict(self.UNAVAILABLE)
        opt_outs = OptOuts(core, locked=goal_targets_frozen(wiring.iron_contract),
                           local_clock=lambda t, c=window: c.local(t).strftime("%a %d %b %H:%M"))
        for key in SWITCHES:
            opt_outs.register(key, lambda user, now, k=key: service.apply_off(k, user, now))
        opt_outs.register_features(features.apply_off, label=lambda key: FEATURES[key][0] if key in FEATURES else None)
        features.request_off, features.withdraw = opt_outs.request_off, opt_outs.withdraw
        # D151: `schedule` for every wearer: their own day ends, weekend wake time and week (PE, no-task and optional days), in THIS
        # database; a change that frees time waits 24 hours while locked, like a switch-off.
        from schedule_settings.service import ScheduleSettings

        def end_fits(end, c=window, room=cfg.unlock_window_max_offset_minutes):
            if not c.work_start < end:
                return f"That's before your day starts ({c.work_start.strftime('%H:%M')})."
            if end.hour * 60 + end.minute + room >= c.quiet_start.hour * 60 + c.quiet_start.minute:
                return "That's too late in the day: the evening has to leave room before quiet hours."
            return None

        schedule = ScheduleSettings(core, db_path=core.db_path, user_id=runtime.wearer_user_id, default_end=window.work_end, valid=end_fits)
        schedule.today = lambda now: window.local(now).date()
        opt_outs.register_schedule(schedule.apply_change, label=schedule.describe)
        schedule.request_change = opt_outs.request_off
        from schedule_settings.alone import AloneSettings
        schedule.alone = AloneSettings(core, db_path=core.db_path, user_id=runtime.wearer_user_id, local=window.local)      # D161
        runtime.schedule = schedule
        service.opt_outs = opt_outs
        service.features_command = lambda user_id, text, now, f=features.command, sc=schedule.command: f(user_id, text, now) or sc(user_id, text, now)
        runtime.opt_outs, runtime.features = opt_outs, features
        runtime.dm_actions["optout"] = OptOutDm(opt_outs, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)

    # ------------------------------------------------------------------ parity 14: the morning report and the protocol ladder

    def _morning_and_protocol(self, runtime, service, cfg, core: CoreDatabase, wiring) -> None:
        """Owner, 2026-11-16 (multi-wearer first): the morning report (on by default) and the protocol ladder (off at the beginner start,
        `protocol on`), exactly as the owner's, over THIS wearer's database: suspended during their wear exemption, paused on
        their vacation; their `morning report` and `protocol` switches apply."""
        checks = wiring.check_ins
        if checks is None or runtime.features is None:
            return
        from obedience.service import IN_CHASTER, get_obedience_today
        from system.composition import window_config_from
        from system.protocol_wiring import build_protocol
        wearer, features = runtime.wearer_user_id, runtime.features
        window = window_config_from(cfg)
        checks.morning_on = True
        from system.wearer_locale import WearerLocaleStore
        own_due = WearerLocaleStore(core).get().morning_due_workday          # D271
        checks.morning_due_workday = datetime_time.fromisoformat(own_due) if own_due else None
        checks.morning_only = lambda: WearerLocaleStore(core).get().morning_only          # D327; read live
        checks.online_since = self._shared.clock.now()
        # Not the execution halt: a new wearer starts halted (no lock actions) while the bot already talks to them.
        checks.morning_suspended = lambda now, rt=runtime: rt.exemptions is not None and rt.exemptions.wear_exemption_in_force(wearer)
        checks.morning_enabled = lambda: features.is_on(wearer, "morning_report")
        def may_offer(now) -> bool:
            """D299 (owner, 2026-12-25: "Then let the other wearers have it too"): once, while they are locked, their kinks are known and kneeling is
            no limit of theirs, and no other question waits for their answer (a new one would replace it)."""
            levels = runtime.kinks.levels() if runtime.kinks is not None else {}
            if not levels or levels.get("protocol") == "limit" or runtime.obedience is None or wiring.vacation.is_paused(wearer, now):
                return False
            source = runtime.lock_source
            if source is None or source.held_lock_id(now) is None or checks.morning_suspended(now):
                return False
            from messaging.typed_actions import has_open_options
            return not has_open_options(core, wearer, now)

        ladder = build_protocol(core, user_id=wearer, check_ins=checks, window_cfg=window, obedience=runtime.obedience, kinks=runtime.kinks,
                                workouts=lambda: features.is_on(wearer, "workouts"), may_offer=may_offer,
                                switch=lambda on, now: features.set(wearer, "protocol", on, now),
                                enabled=lambda: features.is_on(wearer, "protocol"),
                                paused=lambda now: checks.morning_suspended(now) or wiring.vacation.is_paused(wearer, now),
                                todays_task_open=lambda now: any(t["state"].startswith(IN_CHASTER)
                                                                 for t in get_obedience_today(core, wearer, window.local(now).date().isoformat())))
        service.protocol_gate = ladder.gate
        runtime.protocol = ladder
        from system.dm_actions import ObedienceDm, discord_user_resolver
        runtime.dm_actions["protocol"] = ObedienceDm(ladder, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        if runtime.exemptions is not None:
            runtime.exemptions.relock_words, runtime.exemptions.release_words = ladder.relock_words, ladder.release_words
        if getattr(runtime, "release_window", None) is not None:
            runtime.release_window.words = ladder.release_words

    # ------------------------------------------------------------------ parity 13: earning the release, its window, the relock picture

    def _release_and_relock(self, runtime, cfg, core: CoreDatabase, wiring, tokens, connections) -> None:
        """Owner, 2026-11-16 (multi-wearer first), all over THIS wearer's database and Chaster connection:
        - earning the release: a token waits for that day's verified training session or the release lines (the owner's rule);
        - the release window: 2 hours to relock and send a verification picture, unless their `release relock` switch is off;
        - the relock picture after a planned hygiene opening while their hygiene Trust is below 0.70.
        The pictures come from the locks the wearer wears, through their own connection; without it there is no window and no relock
        picture check (unknown never counts against them)."""
        wearer_id = runtime.wearer_user_id
        release_task = wiring.release_task if getattr(wiring.release_task, "user_id", None) == wearer_id else None
        if release_task is not None and runtime.lines is not None:
            from obedience.service import get_training_verified_since
            from release_earning.service import ReleaseEarning
            training = getattr(runtime.obedience, "training", None) if runtime.obedience is not None else None
            earning = ReleaseEarning(
                user_id=wearer_id, last_spend_at=lambda rt=release_task: rt.engine.get_last_spend_at(rt.user_id),
                training_verified_since=lambda since: get_training_verified_since(core, wearer_id, since),
                training_today=(lambda now, tp=training: tp.is_training_day_now(now)) if training is not None else (lambda now: False),
                release_lines_done_since=runtime.lines.release_done_since, assign_release_lines=runtime.lines.assign_release,
                out_now=lambda now, rt=runtime: (rt.exemptions is not None and rt.exemptions.in_force_kind(wearer_id) is not None) or rt.wiring.known_unlocked(now))
            release_task.release_earned = earning.hold
            release_task.release_lines_drop = runtime.lines.drop_release_lines            # D284
        if tokens is None or connections is None or runtime.detectors is None or runtime.detectors.signals is None:
            return
        from chaster.hygiene_policy import HYGIENE_PICTURE_BELOW
        from chaster.lock_directory import LockDirectory
        from chaster.peer_reviews import PeerReviewReader
        from infractions.signals import SignalKind
        from infrastructure.time_format import parse_iso
        from system.composition import window_config_from
        from trust_manager.repository import TrustManager
        s, signals = self._shared, runtime.detectors.signals
        domain = cfg.hygiene_trust_domain or "hygiene"
        directory = LockDirectory(token_manager=tokens, lock_client=s.lock_client, connections=connections)
        reader = PeerReviewReader(token_manager=tokens, lock_client=s.lock_client)

        def photos_on() -> bool:                                          # D162: no photos at all also means no relock picture
            from obedience.service import task_photos_on
            return task_photos_on(core, wearer_id)

        def pictures(start, end):
            now = s.clock.now()
            listing = directory.list_account_locks(user_id=wearer_id, now=now)
            ids = [lock.lock_id for lock in listing.wearer_locks if lock.status == "locked"]
            if not ids:
                return None
            times = reader.picture_times(user_id=wearer_id, lock_ids=ids, now=now)
            return None if times is None else any(start <= t <= end for t in times)

        if runtime.exemptions is not None:
            def hygiene_score():
                state = TrustManager(core.db_path, core=core).get_domain_state(domain)
                return None if state is None else float(state.score)

            def raise_missing_picture(row, now):
                signals.raise_signal(user_id=row["user_id"], kind=SignalKind.RELOCK_PICTURE_MISSING, subject_id=row["id"], trust_domain=domain,
                                     now=now, detail="No verification picture within 30 minutes of relocking after a planned hygiene opening.",
                                     wearer_text="No relock picture arrived in Chaster within 30 minutes of closing your hygiene opening. What happened?",
                                     facts=f"Planned hygiene opening relocked at {row['relocked_at']}; no verification picture by 30 minutes later.",
                                     window=(parse_iso(row["relocked_at"]), now))

            runtime.exemptions.relock_pictures = pictures
            runtime.exemptions.picture_required = lambda _at: photos_on() and (lambda score: score is not None and score < HYGIENE_PICTURE_BELOW)(hygiene_score())
            runtime.exemptions.raise_missing_picture = raise_missing_picture
        if release_task is not None and getattr(wiring.executor, "release_opener", None) is None:    # D159: else the opening's own relock check
            from features.service import get_feature_on
            from release_earning.window import ReleaseWindow
            window = window_config_from(cfg)

            def raise_overrun(row, now):
                signals.raise_signal(user_id=wearer_id, kind=SignalKind.RELEASE_WINDOW_OVERRUN, subject_id=row["authorization_id"], trust_domain=domain,
                                     now=now, detail="No verification picture within the 2-hour window after a release.",
                                     wearer_text="Your release window ended without a verification picture in Chaster. What happened?",
                                     facts=f"Release confirmed at {row['confirmed_at']}; no verification picture by {row['due_at']} + 10 minutes.",
                                     window=(parse_iso(row["confirmed_at"]), now))

            release_window = ReleaseWindow(core, user_id=wearer_id, last_release=lambda rt=release_task: rt.engine.last_confirmed_release(rt.user_id),
                                           pictures=pictures, local_clock=lambda t, c=window: c.local(t).strftime("%H:%M"), raise_overrun=raise_overrun,
                                           stayed_locked=lambda a, b: get_lock_stayed_locked(core, a, b), open_until=lambda t, c=window: session_end(c, t))
            release_window.enabled = lambda: photos_on() and get_feature_on(core, wearer_id, "release_relock")
            runtime.release_window = release_window

    # ------------------------------------------------------------------ parity 12: obedience tasks

    # A new wearer's limits and gear are unknown until onboarding asks (roadmap D8): these start off and the gear list starts empty.
    SEEDED_OFF = ("erotic_tasks", "workouts", "temptations", "protocol", "recovery_tasks", "task_board",   # owner, 2026-11-16: the beginner level starts with these off
                  "duolingo",                    # D150: only for a wearer who learns on Duolingo; `duolingo on` starts it
                  "sleep_score")                 # D151: only for a wearer with a Sleep Score app; `sleep score on` starts it

    def _obedience(self, runtime, service, cfg, core: CoreDatabase) -> None:
        """Owner, 2026-11-16 (multi-wearer first): the daily obedience task for an additional wearer, on THEIR confirmed paired lock through
        their spot checks' Chaster setup, missed ones through their own detector questions. Erotic tasks and workouts start OFF (their
        limits and gear are not known yet; `erotic tasks on` / `workouts on` start them) and the gear list starts empty (`gear add`).
        Their training plan is their own (owner, 2026-11-17): `workouts` waits until they approve the plan the owner wrote for them."""
        if runtime.features is None:
            return
        runtime.features.seed_off(runtime.wearer_user_id, self.SEEDED_OFF, self._shared.clock.now())
        # Owner, 2026-11-17: their erotic tasks are written by the owner from their limits and approved by them one by one (custom_tasks/).
        from custom_tasks.service import CustomTasks
        custom = CustomTasks(core, user_id=runtime.wearer_user_id)
        runtime.custom_tasks = custom
        # D152 (owner, 2026-12-09: "highly adaptable to different people's kinks"): their kink profile and the shared catalogue beside the
        # tasks the owner writes for them; asked once while the profile is empty.
        from kinks.service import KinkProfile
        from obedience.service import effective

        def owned_gear(rt=runtime):
            return effective(rt.obedience.owned_gear()) if rt.obedience is not None else frozenset()

        kinks = KinkProfile(core, user_id=runtime.wearer_user_id, owned=owned_gear)
        kinks.keep_limit = custom.add_hard_limit          # D157: a limit that is no area is kept in their own words
        runtime.kinks = kinks
        from system.wearer_own_words import OwnWords
        own = runtime.own_words = OwnWords(user_id=runtime.wearer_user_id, obedience=None, kinks=kinks, custom=custom, features=runtime.features)

        # D160's ordinary sentences come later in the message path (system/wearer_everyday.py, D161): a finding's explanation, an exemption's
        # reason and an open check-in are heard first.
        service.custom_tasks_command = lambda user_id, text, now: custom.command(user_id, text, now) or kinks.command(user_id, text, now)

        def erotic_not_yet(user_id=None, c=custom, k=kinks):
            if c.not_yet(user_id) is None or k.not_ready() is None:
                return None
            return f"Erotic tasks aren't available for you yet. {k.not_ready()} Your keyholder can also write tasks for you (`tasks`)."

        runtime.features.unavailable["erotic_tasks"] = erotic_not_yet
        runtime.extra_ticks.append(("kink questionnaire", kinks.ask_tick))
        runtime.features.unavailable["workouts"] = custom.plan_not_yet
        runtime.features.unavailable["temptations"] = custom.temptation_not_yet
        from advanced_mode.repository import AdvancedModeAdministration       # owner, 2026-11-16: a new wearer starts at Beginner
        AdvancedModeAdministration(core.db_path, core=core).start_new_wearer_at_beginner(now=self._shared.clock.now())
        if runtime.proof_checks is None or runtime.detectors is None or runtime.detectors.signals is None:
            runtime.notes.append("Daily obedience tasks are NOT active for this wearer: they need the spot checks and the detector questions.")
            return
        from system.composition import window_config_from
        from system.dm_actions import ObedienceDm, discord_user_resolver
        from system.obedience_wiring import build_obedience
        obedience = build_obedience(cfg, core, proof_checks=runtime.proof_checks, signals=runtime.detectors.signals,
                                    window_cfg=window_config_from(cfg), notes=runtime.notes, exemptions=runtime.exemptions,
                                    features=runtime.features, training_plan=custom.training_plan,
                                    alone=runtime.schedule.alone.hours if getattr(runtime, "schedule", None) is not None else None)
        if obedience is None:
            return
        obedience.default_owned = frozenset()
        obedience.generic_names = True                    # leak audit: pieces by role, and the wearer's own names in task texts
        obedience.custom = custom                         # only their own approved tasks, never the owner's catalogue
        obedience.kinks = runtime.kinks                   # D152: and the shared catalogue, from their kink profile
        runtime.obedience = obedience
        from system.plans_wiring import wire_plans        # owner, 2026-11-29: "I have plans" for every wearer
        wire_plans(obedience, core, service, getattr(getattr(runtime, "wiring", None), "daily", None))
        own.attach(obedience)
        service.gear_command = lambda user_id, text, now: ((own.command(user_id, text, now) if own.is_gear_list(user_id, text) else None)
                                                           or obedience.gear_command(user_id, text, now))
        service.extra_task_command = obedience.extra_task_command
        runtime.dm_actions["obedience"] = ObedienceDm(obedience, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        # Owner, 2026-11-17: their own training plan once they approve it: `log`, `extra training` and the Monday buttons, as the owner's.
        from system.dm_actions import TrainingDm
        service.training_log, service.training_extra = obedience.training.log, obedience.training.extra
        runtime.dm_actions["training"] = TrainingDm(obedience.training, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        # Owner, 2026-11-17: the weekly task board, generic tasks only (nothing of the owner's), behind their `task board` switch (off at the start).
        from system.obedience_wiring import build_task_board
        features, wearer = runtime.features, runtime.wearer_user_id
        board = build_task_board(core, obedience, window_config_from(cfg), generic=True, enabled=lambda: features.is_on(wearer, "task_board"))
        runtime.extra_ticks.append(("task board", board.tick))
        runtime.dm_actions["board"] = ObedienceDm(board, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        if runtime.opt_outs is not None:
            from obedience.service import GEAR
            opt_outs = runtime.opt_outs
            opt_outs.register_gear(lambda user, piece, now, ob=obedience: ob.set_gear(piece, 0, now, reason="asked_after_24h"),
                                   label=lambda piece: GEAR.get(piece, piece))
            obedience.remove_wait = lambda user, piece, now, o=opt_outs: o.request_off(user, f"gear:{piece}", now)
            obedience.add_hook = lambda user, piece, now, o=opt_outs: o.withdraw(user, f"gear:{piece}", now)

    # ------------------------------------------------------------------ temptations (owner, 2026-11-17)

    def _temptations(self, runtime, cfg, core: CoreDatabase, wiring) -> None:
        """Their own temptations: only ones the owner wrote for them and they approved, fitting their gear; `temptations on` (off at the
        start) waits for the first approved one. Blocked like the owner's: a wear exemption, their vacation, a Penalty Window."""
        custom, features, obedience = runtime.custom_tasks, runtime.features, runtime.obedience
        if custom is None or features is None or obedience is None:
            return
        import random
        from obedience.service import effective
        from system.composition import window_config_from
        from system.dm_actions import ObedienceDm, discord_user_resolver
        from system.protocol_wiring import window_left_hours_for
        from system.temptation_wiring import build_temptations
        wearer, rng, window_left = runtime.wearer_user_id, random.SystemRandom(), window_left_hours_for(core)

        def offer_text() -> str | None:
            owned = effective(obedience.owned_gear())
            fits = [t for t in custom.temptations() if t.needs <= owned]
            return rng.choice(fits).text if fits else None

        def blocked(now) -> bool:
            return (not features.is_on(wearer, "temptations")
                    or (runtime.exemptions is not None and runtime.exemptions.wear_exemption_in_force(wearer))
                    or wiring.vacation.is_paused(wearer, now) or window_left(now) is not None)

        runtime.temptations = build_temptations(core, user_id=wearer, window_cfg=window_config_from(cfg), blocked=blocked, offer_text=offer_text)
        runtime.dm_actions["temptation"] = ObedienceDm(runtime.temptations, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)

    # ------------------------------------------------------------------ recovery tasks, lines on paper, the weekly review, health uses

    def _duolingo(self, runtime, service, core: CoreDatabase, window) -> None:
        """D150 (owner, 2026-12-08: "Make it a feature that is able for other users too"): the Duolingo streak screenshot (D148) for THIS
        wearer, behind their `duolingo` switch, which starts off. The day's +0.05 comes through their own daily evaluation."""
        try:
            from features.service import get_feature_on
            from learning.duolingo import READ_PROMPT, READ_SCHEMA, DuolingoStreak
            from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL, ollama_reader
            wearer = runtime.wearer_user_id
            duolingo = DuolingoStreak(core, user_id=wearer, read=ollama_reader(self._shared.config.ollama_host, SLEEP_PHOTO_MODEL, prompt=READ_PROMPT,
                                                                                 schema=READ_SCHEMA),
                                      today=lambda now: window.local(now).date(), local=window.local,
                                      enabled=lambda: get_feature_on(core, wearer, "duolingo"))
        except Exception:
            logger.exception("Tenant %s: Duolingo could not be set up; NOT active.", runtime.tenant_id)
            return
        service.duolingo = duolingo
        runtime.extra_ticks.append(("duolingo", duolingo.remind_tick))

    def _recovery_paper_review(self, runtime, service, cfg, core: CoreDatabase, wiring, coach_dm) -> None:
        """Owner, 2026-11-17 ("make all the things available for other users, if they choose so, just customisable to their needs"), the
        owner's own pieces for THIS wearer, over THIS database:
        - verified recovery tasks during a Penalty Window (on their paired lock through their spot checks), behind their `recovery tasks`
          switch (off at the start);
        - lines on paper shown as a Chaster task, as the owner's (their `lines` switch applies);
        - the weekly review (Sunday 19:00, their own `weekly review` switch), with the coach active;
        - health uses counted (G2): from the 3rd in 7 days they are asked once a week; nothing is restricted."""
        from datetime import time as dt_time
        from system.composition import window_config_from
        from system.dm_actions import RecoveryDm, discord_user_resolver
        from system.health_pattern import HealthPattern, health_uses, week_label
        from infrastructure.time_format import iso as iso_time
        s, wearer, window = self._shared, runtime.wearer_user_id, window_config_from(cfg)
        resolve = discord_user_resolver(core)
        health = HealthPattern(core, user_id=wearer, iso_week=week_label(window.local), paused=lambda now: wiring.vacation.is_paused(wearer, now))
        runtime.extra_ticks.append(("health pattern", health.tick))
        self._self_care(runtime, service, core, window)                  # D285
        from system.milestones_wiring import build_milestones     # D116: days in their paired lock and tasks done (`milestones off`)
        source = runtime.lock_source
        runtime.extra_ticks.append(("milestones", build_milestones(core, user_id=wearer, lock_days=getattr(source, "lock_days", None)).tick))
        self._duolingo(runtime, service, core, window)
        self._sleep_score(runtime, service, core, window)                # D151
        self._conversation_starter(runtime, service, core, window)       # D188
        recovery = None
        checks = runtime.proof_checks
        if checks is not None:
            from system.recovery_wiring import build_recovery_tasks, recovery_tick
            recovery = build_recovery_tasks(core, proof_checks=checks, window_cfg=window, notes=runtime.notes)
            if recovery is not None:
                enabled = (lambda: runtime.features.is_on(wearer, "recovery_tasks")) if runtime.features is not None else (lambda: False)
                if runtime.features is not None:                          # D162: hours off a penalty are earned with proof only
                    runtime.features.unavailable["recovery_tasks"] = lambda _u, pc=checks: None if pc.photos() else (
                        "Chores that shorten a penalty need a photo as proof, and I ask you for none. So there are none.")
                runtime.extra_ticks.append(("recovery tasks", lambda now, r=recovery, e=enabled: recovery_tick(r, now, e)))
                runtime.dm_actions["recovery"] = RecoveryDm(recovery, resolve_user=resolve, now=s.clock.now)
            if runtime.lines is not None and checks.photos():             # D162: without photos, lines are typed in the chat (read at the start)
                from lines.service import PaperPort
                ob = runtime.obedience
                runtime.lines.paper = PaperPort(
                    chaster=checks.chaster, lock_id=checks.ports.lock_id, halted=checks.ports.halted,
                    slot_taken=lambda pc=checks, rt=recovery, ob=ob: (
                        pc.get_open_check() is not None or (rt is not None and rt.has_open_task())
                        or (ob is not None and (ob.has_open_task() or ob.due_now(s.clock.now())))))
                runtime.extra_ticks.append(("lines on paper", runtime.lines.paper_tick))
                if ob is not None:                       # D277: as for the owner (2026-11-30), a waiting sheet steps aside for their task
                    ob.yield_slot = lambda lock, current, now, ls=runtime.lines: ls.yield_sheet(lock, (current or {}).get("id"), now)
        from system.weekly_review_wiring import build_weekly_review
        review = build_weekly_review(core, coach_dm=coach_dm, proof_checks=checks, vacation=wiring.vacation, window_cfg=window, notes=runtime.notes)
        if review is None:
            return
        service.weekly_review = review
        if getattr(runtime, "obedience", None) is not None:
            from system.plans_wiring import wire_weekly
            wire_weekly(review, core, runtime.obedience.user_id)
        runtime.extra_ticks.append(("weekly review", review.run))
        midnight = lambda d: window.to_utc(d, dt_time(0, 0))
        review.health_between = lambda start, end: health_uses(core, wearer, midnight(start), midnight(end))
        if recovery is not None:
            review.recovery_between = recovery.get_tasks_between
        if runtime.lines is not None:
            lines = runtime.lines
            review.lines_between = lines.get_lines_between
            review.lines_owed = lambda: lines.open_lines(wearer)
            review.promises_between = lambda start, end: lines.get_promises_between(iso_time(midnight(start)), iso_time(midnight(end)))

    # ------------------------------------------------------------------ parity 11: lines

    def _lines(self, runtime, service, core: CoreDatabase, wiring, wearer_id: str, check_in_domain: str = "routine") -> None:
        """Owner, 2026-11-16 (multi-wearer first): lines for every confirmed incident, typed in the DM (paper lines stay owner-only), with
        swats or a written request as the other choices; owed lines hold the next hygiene opening and a release. The wearer's `lines`
        feature switch applies. Everything over THIS tenant's database."""
        from features.service import get_feature_on_in_transaction
        from lines.service import LineService
        from system.dm_actions import ObedienceDm, discord_user_resolver
        line_service = LineService(core, user_id=wearer_id)
        line_service.enabled = lambda tx, u=wearer_id: get_feature_on_in_transaction(tx, u, "lines")
        from system.supervision_notice import supervision_notice_consumers
        runtime.lines = line_service
        runtime.extra_consumers = {"lines": line_service.consumers(),     # owner, 2026-12-06: a DM when supervision starts and ends
                                   "supervision_notice": supervision_notice_consumers(wearer_id, check_in_domain)}
        service.lines = line_service
        runtime.dm_actions["lines"] = ObedienceDm(line_service, resolve_user=discord_user_resolver(core), now=self._shared.clock.now)
        if runtime.exemptions is not None:
            runtime.exemptions.lines_open = line_service.open_lines
            runtime.exemptions.lines_set_since = line_service.get_set_finished_since          # D234
        if wiring.release_task is not None and getattr(wiring.release_task, "user_id", None) == wearer_id:
            wiring.release_task.release_debt = lambda u=wearer_id: line_service.open_lines(u)

    # ------------------------------------------------------------------ slice 8: the coach and the spot checks (work queue Q9)

    def _coach(self, cfg, core: CoreDatabase, wiring, task_runtime, task_catalog, coaching):
        if not getattr(cfg, "enable_coach", False):
            return None
        from datetime import time as dt_time, timedelta
        from system.coach_dm import active_task_reader, build_coach, goal_targets_frozen
        from system.composition import window_config_from
        window = window_config_from(cfg)
        return build_coach(cfg, core, clock=self._shared.clock, targets_frozen=goal_targets_frozen(wiring.iron_contract), paused=wiring.vacation.is_paused,
                           today=lambda now: window.local(now).date(), local_now=window.local,
                           active_task=active_task_reader(task_runtime, task_catalog), memory=coaching,
                           day_bounds=lambda d: (window.to_utc(d, dt_time(0, 0)), window.to_utc(d + timedelta(days=1), dt_time(0, 0))),
                           to_utc=window.to_utc, quiet=(window.quiet_start, window.quiet_end))

    def _proof_checks(self, tenant_id: str, runtime, service, cfg, core: CoreDatabase, coach_dm, wiring) -> None:
        """Spot checks on THIS wearer's confirmed paired lock (a Chaster task through the platform keyholder), on by default once disclosed,
        `proof checks off` at any time. Needs the detector questions (a failed check is asked about first)."""
        detectors = runtime.detectors
        if detectors is None or detectors.signals is None:
            runtime.notes.append("Spot checks are NOT active for this wearer: they need the detector questions (the wearer's Chaster connection).")
            return
        from system.composition import window_config_from
        from system.dm_actions import ProofDm, discord_user_resolver
        from system.proof_wiring import build_proof_checks
        s = self._shared

        class _TenantLock:
            def current(self, now=None, source=runtime.lock_source):
                return source.held_lock_id(now)               # D159: None once the lock is known to have ended

        notes: list[str] = []
        checks = build_proof_checks(dataclasses.replace(cfg, release_lock_id="auto"), core, coach_dm=coach_dm, signals=detectors.signals,
                                    keyholder_tokens=s.keyholder_background_tokens or s.keyholder_token_manager, lock_client=s.lock_client,
                                    owner_lock=_TenantLock(), vacation=wiring.vacation, window_cfg=window_config_from(cfg), clock=s.clock, notes=notes)
        runtime.notes.extend(notes)
        if checks is None:
            return
        from obedience.service import task_photos_on
        checks.photos = lambda u=runtime.wearer_user_id: task_photos_on(core, u)        # D162: the owner's switch, read by every user of task photos
        runtime.proof_checks = checks
        runtime.dm_actions["proof"] = ProofDm(checks, resolve_user=discord_user_resolver(core), now=s.clock.now)
        service.proof_switch = checks.set_switch

    # ------------------------------------------------------------------ parity 7: photo check-ins (work queue Q7)

    def _photo_check_ins(self, runtime, service, wiring, wearer_id: str, tokens, connections) -> None:
        """Off until the wearer sends `photo check-ins on` themselves (the consent fails closed). The pictures are read from the locks THIS
        wearer wears, through their own connection; none is sent during their wear exemption."""
        if wiring.check_ins is None or tokens is None or connections is None:
            return
        from chaster.lock_directory import LockDirectory
        from chaster.peer_reviews import PeerReviewReader
        from supervision.photo_check_ins import PhotoCheckInSwitch
        s = self._shared
        directory = LockDirectory(token_manager=tokens, lock_client=s.lock_client, connections=connections)
        reader = PeerReviewReader(token_manager=tokens, lock_client=s.lock_client)

        def photo_times(now):
            listing = directory.list_account_locks(user_id=wearer_id, now=now)
            ids = [lock.lock_id for lock in listing.wearer_locks if lock.status == "locked"]
            return reader.picture_times(user_id=wearer_id, lock_ids=ids, now=now) if ids else None

        wiring.check_ins.photo_times = photo_times
        source = runtime.lock_source
        if source is not None and hasattr(source, "lock_days"):     # D151: A5, more photo check-ins on a long lock, from their paired lock
            wiring.check_ins.lock_days = lambda now, src=source: (lambda found: None if found is None else found[1])(src.lock_days(now))
        wiring.check_ins.photo_suspended = (lambda now, rt=runtime, u=wearer_id:
                                            rt.exemptions is not None and rt.exemptions.wear_exemption_in_force(u))
        service.photo_check_ins = PhotoCheckInSwitch(consent=wiring.check_ins.photo_consent, user_id=wearer_id)

    # ------------------------------------------------------------------ parity 6: detectors and the judge (work queue Q6)

    def _detectors(self, path: Path, core: CoreDatabase, cfg, wearer_id: str, tokens, connections, wiring):
        """Hygiene misuse, lock claims and the one question-and-judge path, through THIS wearer's own Chaster connection and signals;
        incidents go to the tenant's own Penalty Engine. Needs the wearer's Chaster connection; without it nothing is watched (a note says so)."""
        s = self._shared
        if tokens is None or connections is None:
            return None
        from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
        from infractions.wiring import build_detectors
        from system.keyholder_lock_source import get_lock_stayed_locked
        complete = None
        if s.model is not None:
            def complete(system_prompt: str, user_message: str, model=s.model) -> str:
                return model.generate(request=ModelGenerationRequest(
                    messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=system_prompt), ModelMessage(role=ModelMessageRole.USER, content=user_message)),
                    max_output_characters=600, deterministic=True))
        # The watches list the locks THIS wearer wears, through their own connection; the "owner" of a tenant's questions is the wearer.
        own = dataclasses.replace(cfg, chaster_execution_keyholder_user_id=wearer_id, owner_user_id=wearer_id)
        return build_detectors(own, core, token_manager=tokens, lock_client=s.lock_client, connections=connections,
                               vacation=wiring.vacation, complete=complete, stayed_locked=lambda a, b, c=core: get_lock_stayed_locked(c, a, b))

    # ------------------------------------------------------------------ parity 5: exemptions and hygiene openings (work queue Q5)

    def _exemptions(self, tenant, path: Path, core: CoreDatabase, cfg, db, wearer_id: str, source):
        """Same rules as the owner's, in THIS wearer's database: the judge decides requests (no keyholder button), hygiene openings follow the
        wearer's own hygiene Trust, and an opening acts only on the tenant's CONFIRMED paired lock after the owner cleared this tenant's execution
        halt. The relock picture, lines and recovery tasks have their own wiring (recovery tasks for other wearers since 2026-11-17). (None, None) when exemptions are off."""
        s = self._shared
        if not getattr(s.config, "enable_exemptions", False):
            return None, None
        from datetime import timedelta
        from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
        from exemptions.judge import ExemptionJudge
        from exemptions.let_out import EXEMPTION, HYGIENE, PARTNER, WAYS, let_out_request
        from exemptions.service import ExemptionService, gives_own_reason, is_exemption_request, is_hygiene_request, is_partner_request
        from infractions.hygiene import policy_for
        from system.composition import build_tenant_exemption_opening
        from system.penalty_policy import make_penalty_engine
        from trust_manager.repository import TrustManager

        opening = build_tenant_exemption_opening(cfg, core, token_manager=s.keyholder_token_manager, lock_client=s.lock_client, lock_of=source.held_lock_id,
                                                 halt_source=s.platform_halt, clock=s.clock)
        domain = cfg.hygiene_trust_domain or "hygiene"

        def allowance(trust=TrustManager(path, core=core)):
            state = trust.get_domain_state(domain)
            policy = policy_for(float(state.score) if state is not None else 0.0)
            return policy.breaks_per_week, policy.session_minutes

        service = ExemptionService(path, core=core, owner_user_id=None, penalties=make_penalty_engine(core), opening=opening, hygiene_allowance=allowance)
        service.hygiene_trust_domain = domain
        if s.notify_owner is not None:             # D159: "your keyholder has been told" was said to them, and nobody was told
            service.tell_owner = lambda key, text: s.notify_owner(f"{tenant.id}:{key}", f"{tenant.display_name}: {text}")
        from zoneinfo import ZoneInfo
        service.local_zone = ZoneInfo(cfg.app_timezone)                 # D108: the wearer's own evening
        from schedule_settings.service import week_days_for
        from schedule_settings.service import days_off_for
        service.days_off = days_off_for(path)                      # D281
        service.school_days = week_days_for(path, "pe")                 # D151: their own PE days (`schedule pe`), none at the start
        from system.partner_wiring import wire_partner
        wire_partner(service)
        if s.model is not None:
            def complete(system_prompt: str, user_message: str, model=s.model) -> str:
                return model.generate(request=ModelGenerationRequest(
                    messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=system_prompt), ModelMessage(role=ModelMessageRole.USER, content=user_message)),
                    max_output_characters=600, deterministic=True))
            service.set_judge(ExemptionJudge(complete))

        def reply(user_id, text, now):
            if user_id != wearer_id:
                return None
            counted = service.count_as_partner(user_id, text, now)         # D309: "can my release count as our weekly time?"
            if counted is not None:
                return counted
            asked = (HYGIENE if is_hygiene_request(text) else PARTNER if is_partner_request(text) else EXEMPTION if is_exemption_request(text)
                     else let_out_request(text))           # D159: "can you unlock me to clean?", in their own words
            if asked == HYGIENE:
                return service.start_hygiene(user_id, now)
            if asked == PARTNER:                # owner, 2026-11-29: a release with a partner, every wearer
                return service.start_partner(user_id, now)
            if asked == WAYS and service.opens_locks:
                from application.models import OutgoingMessage
                return OutgoingMessage(text=self._ways_out(core, user_id, service))
            from exemptions.service import is_extension_request
            if asked == EXEMPTION or (asked is None and is_extension_request(text)):     # D212: more time while one runs, in plain words
                longer = service.ask_longer(user_id, text, now)
                if longer is not None:
                    return longer
            if asked != EXEMPTION:
                return None
            try:                                # D159: the owner's fix of 2026-12-01: a reason in this message is the reason, not what came before it
                earlier = [] if gives_own_reason(text) else [t for t in db.get_user_texts_since(now - timedelta(minutes=15)) if t != text][-3:]
            except Exception:
                log_fallback(logger, "What they wrote just before could not be read; only this message counts as the reason.")
                earlier = []
            return service.start(user_id, now, said="\n".join([*earlier, text]))

        return service, reply

    # ------------------------------------------------------------------ parity 3: the tenant's own notification queue

    def _chaster_default(self, tenant, chat, wearer_id: str, core: CoreDatabase, now):
        """Owner, 2026-11-28 ("Make the chaster default"): a wearer who joined over Chaster reads everything there; their route is set once
        (their conversation with the keyholder account). Returns (routes, typed answers, adapter) when the chat stack exists, else None."""
        if not chat:
            return None
        from messaging.models import ChannelType
        from messaging.typed_actions import TypedActions
        channel, adapter, poller, holder = chat
        routes = holder["routes"]
        if tenant.moved_to_discord_at is not None:
            from system.discord_move import settle
            if settle(routes, wearer_id, now):
                logger.info("Tenant %s: their messages go to Discord now; their Chaster chat stays readable.", tenant.id)
        if not tenant.discord_id and routes.get_route(wearer_id).channel is not ChannelType.CHASTER:
            try:
                result = channel.opt_in_chaster(wearer_id, now)
                logger.info("Tenant %s: Chaster channel %s.", tenant.id, result.status.value)
            except Exception:
                logger.exception("Tenant %s: the Chaster channel could not be set.", tenant.id)
        return routes, TypedActions(core), adapter

    def _notifications(self, path: Path, core: CoreDatabase, cfg, wearer_id: str, discord_id: str | None, *, chaster_parts=None):
        """(queue, dispatcher) over THIS tenant's database. Delivery reaches only this tenant's wearer (any other user id is undeliverable), and
        routine notices wait for the end of the wearer's own quiet hours (an unreadable layout holds them, like the owner's)."""
        from notifications.dispatcher import NotificationDispatcher
        from notifications.queue import NotificationQueue
        from schedule_windows.windows import WindowKind, classify
        from system.composition import window_config_from

        try:
            windows = window_config_from(cfg)
        except ValueError:
            windows = None

        def is_quiet(now) -> bool:
            if windows is None:
                raise ValueError("no valid quiet hours")
            return classify(windows, now) is WindowKind.QUIET

        queue = NotificationQueue(path, core=core)
        extra = {}
        if chaster_parts is not None:
            from messaging.router import MessageRouter
            routes, typed, adapter = chaster_parts
            extra = {"chaster_router": MessageRouter(routes=routes, adapters=[adapter]), "typed": typed, "now": self._shared.clock.now}
            if discord_id and routes.get_reading_conversation(wearer_id) is not None:
                from messaging.routes import ReadingRoutes
                extra["chaster_fallback"] = MessageRouter(routes=ReadingRoutes(routes), adapters=[adapter])
        from notifications.dispatcher import SETTLE
        from visuals.style import heading_for
        return queue, NotificationDispatcher(queue, deliver=self._shared.notification_delivery_factory(wearer_id, discord_id, **extra),
                                             is_quiet=is_quiet, settle=SETTLE, label_for=heading_for)

    # ------------------------------------------------------------------ Phase E5: per-tenant Chaster chat

    def _chat_stack(self, tenant_id: str, path: Path, core: CoreDatabase, wearer_id: str, wearer_connections, *,
                    chaster_account: str | None = None):
        """(channel service, adapter, poller, holder) over THIS tenant's database, or None when chat is off or the bot is not ready.
        The wearer's Chaster account is the CONFIRMED pairing's account, or else the wearer's own connected account; the chat routes, polling
        state and seen ids live in the tenant's own tables (migrations 032 / 033)."""
        s = self._shared
        bot_id = s.config.chaster_execution_keyholder_user_id
        tokens = s.keyholder_background_tokens or s.keyholder_token_manager
        if not s.chat_enabled or not bot_id or tokens is None or s.keyholder_connections is None:
            return None
        from chaster.conversation_client import ChasterConversationClient
        from messaging.channel_service import ChannelPreferenceService
        from messaging.chaster_adapter import ChasterMessagingAdapter
        from messaging.chaster_poller import ChasterConversationPoller
        from messaging.routes import MessageRouteRepository

        registry = self._registry

        def account_of(user_id: str) -> str | None:
            if user_id != wearer_id:
                return None                                       # only this tenant's wearer has a Chaster identity here
            tenant = registry.get(tenant_id)
            if tenant is not None and (tenant.lock_ready or (chaster_account and tenant.joined_over_chaster)):
                return tenant.chaster_account_id          # owner, 2026-11-28: a wearer who joined over Chaster is that account
            own = wearer_connections.get(user_id) if wearer_connections is not None else None
            return None if own is None else own.chaster_account_id

        holder: dict = {}

        from messaging.typed_actions import ActionDispatcher, TypedActions
        typed = TypedActions(core)

        def turn(unified):
            user_id, text, message_id = unified.user_id, unified.content, (unified.raw_payload or {}).get("chaster_message_id")
            from messaging.chaster_reply import ChasterReply
            reply = _turn(user_id, text, message_id, unified)
            if reply is not None:                                  # D177: a fault is for the log, not for the wearer
                reply = replace(reply, text=without_fault(reply.text)) if isinstance(reply, ChasterReply) else without_fault(reply)
            # Owner, 2026-12-12: no "(You sent this while I was offline.)" any more; she answers as at the time it was sent.
            from database.database import Database as _Db
            from messaging.chaster_log import log_chaster_exchange
            said = getattr(reply, "text", reply)
            log_chaster_exchange(_Db(path, core=core), now=s.clock.now(), text=text, reply=said, conversation_id=None, message_id=message_id, pictures=len(unified.pictures))
            return reply

        def _turn(user_id: str, text: str, message_id: str | None, unified):
            # The Chaster channel in full (owner, 2026-11-28): as for the owner, a typed answer presses the option in THIS tenant's runtime,
            # anything else is handled like a Discord DM, and buttons in the reply become numbered options.
            from messaging.late import NOT_OPENED, moment_of, too_late_to_open
            now, done = s.clock.now(), None
            moment, late = moment_of(unified, now)                 # D171: one sent while the PC was off counts at the time it was sent
            runtime = holder.get("runtime")
            if getattr(runtime, "silence", None) is not None:
                runtime.silence.heard(moment, now)                 # D312
            pre = s.chaster_pre.get("fn")
            if pre is not None:
                try:
                    said = pre(tenant_id, text)
                except Exception:
                    logger.exception("Tenant %s: a gateway command over Chaster failed.", tenant_id)
                    said = None
                if isinstance(said, tuple):                        # D157: settings in a part of the message; the rest is answered below
                    done, text = said
                elif said:
                    return said
            picked = typed.match(user_id, text, moment)
            exemptions, obedience = getattr(runtime, "exemptions", None), getattr(runtime, "obedience", None)
            if late and ((picked is not None and too_late_to_open(picked)) or (picked is None and exemptions is not None and exemptions.awaiting_reason(user_id))):
                out = OutgoingMessage(text=NOT_OPENED)
            elif late and picked is not None and picked.startswith("obedience:done:") and obedience is not None:
                said = obedience.press(user_id=user_id, row_id=picked.rpartition(":")[2], action="done", now=moment)
                out = said if isinstance(said, OutgoingMessage) else OutgoingMessage(text=said)
            elif picked is not None and runtime is not None:
                out = ActionDispatcher(lambda: runtime.dm_actions).press(user_id, picked)
            else:
                images = adapter.fetch_pictures(unified)           # D168: read by the seal check, the Sleep Score and Duolingo only
                out = holder["service"].handle_message_as(user_id, text, moment, external_message_id=message_id, images=images, pictures_unread=len(unified.pictures) - len(images))
            # D117: the follow-ups and their buttons in the same message, the cards (charts, task cards) as pictures.
            from messaging.chaster_reply import chaster_reply
            from visuals.cards import render
            if done is not None:
                out = OutgoingMessage(text=done) if out is None or out.held else replace(out, text=f"{done}\n\n{out.text}")
            return chaster_reply(out, typed=typed, user_id=user_id, now=now, picture_for=render)

        async def handler(unified):
            import asyncio
            return await asyncio.to_thread(turn, unified)

        routes = MessageRouteRepository(path, core=core)
        client = s.conversation_client or ChasterConversationClient()
        channel = ChannelPreferenceService(routes=routes, connections=s.keyholder_connections, token_manager=tokens, client=client,
                                           bot_user_id=bot_id, chaster_messaging_enabled=True, chaster_account_of=account_of)
        adapter = ChasterMessagingAdapter(token_manager=tokens, client=client, connections=s.keyholder_connections, bot_user_id=bot_id,
                                          clock=s.clock, handler=handler)
        poller = ChasterConversationPoller(path, core=core, routes=routes, connections=s.keyholder_connections, token_manager=tokens,
                                           client=client, adapter=adapter, bot_user_id=bot_id, clock=s.clock, chaster_account_of=account_of)
        holder["routes"] = routes
        return channel, adapter, poller, holder
