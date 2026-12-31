"""
bot/discord_bot.py

The Discord adapter — Phase 3.1's minimal vertical slice. Deliberately
a THIN layer: this file's only responsibilities are

  1. connecting to Discord and filtering to direct messages,
  2. converting a discord.Message into a channel-agnostic
     application.models.IncomingMessage,
  3. calling application.service.ApplicationService.handle_message()
     (the ONLY call this file makes into the rest of the system --
     never a domain module directly, never a `_*_in_transaction` method),
  4. sending the returned OutgoingMessage.text back to the same DM,
  5. raw audit logging of both sides of the exchange (Phase 0's
     conversation_messages table -- an adapter-level concern, since the
     Discord-specific channel/message ids it records are inherently
     about THIS channel, not something the channel-agnostic application
     layer should know about),
  6. catching and logging any exception so a single bad message can
     never crash the bot or leak an internal error to the user.

No command parsing, no domain logic, and no decision-making lives here
-- see application/README.md for the actual boundary and
application/service.py for what "status"/"help" actually do.

Running:
    python -m bot.discord_bot
"""

from __future__ import annotations

import asyncio
import os
import collections
import logging
import time
from pathlib import Path
import uuid

import discord

from bot.typing_pause import typing_in
from application.models import EmbedSpec, IncomingMessage
from application.service import ApplicationService
from chaster.callback_listener import ChasterCallbackListener
from chaster.callback_service import ChasterCallbackService, build_real_identity_resolver
from chaster.llm_tools import ChasterToolExecutor
from chaster.lock_client import ChasterLockClient
from chaster.oauth_client import ChasterOAuthClient
from chaster.repository import ChasterConnectionRepository
from chaster.token_encryptor import TokenEncryptor, TokenEncryptorConfigurationError
from chaster.token_manager import ChasterTokenManager
from conversation_engine.context_providers.active_task_provider import ActiveTaskContextProvider
from conversation_engine.context_providers.iron_contract_provider import IronContractContextProvider
from conversation_engine.context_providers.lock_state_provider import LockStateContextProvider
from conversation_engine.engine import ConversationEngine
from conversation_engine.ollama_adapter import OllamaConversationModel
from conversation_engine.subject_queue import SubjectConversationQueue
from lock_state.repository import LockState
from task_catalog.repository import TaskCatalog
from task_runtime.repository import TaskRuntime
from core.config import Config, ConfigError
from memory_system.working_memory import InMemoryWorkingMemory
from database.database import Database
from database.models import ConversationMessage, MessageRole
from datetime import time as dt_time, timedelta

from infrastructure.clock import Clock, SystemClock

REPLAY_MAX_AGE = timedelta(days=3)          # older unanswered DMs are history, not something to answer now
GATHER_STEP, GATHER_QUIET, GATHER_MAX = 0.5, 5.0, 30.0       # D189: seconds; a reply waits until they have stopped writing
TYPING_LASTS = 10.0                                            # Discord shows "typing" about this long after each signal
REPLAY_MAX_MESSAGES = 30
REPLAY_WAIT_SECONDS = 180
# BOOTSTRAP_DEFAULT(owner=undecided, mechanism=code): chat older than this is no longer part of the conversation the model reads (owner, 2026-11-12).
WORKING_MEMORY_MAX_AGE = timedelta(hours=36)
WARMUP_ATTEMPTS = 40                       # 40 x 30 s: Ollama has 20 minutes to come up after a start
WARMUP_PAUSE_SECONDS = 30.0
from infrastructure.database import Database as CoreDatabase
from infrastructure.decision_log import about_wearer, conversation_log
from bot.checkin_sender import DiscordCheckInSender
from conversation_engine.context_providers.release_phase_provider import ReleasePhaseContextProvider
from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
from exemptions.service import ExemptionService, is_exemption_request, is_hygiene_request, is_partner_request
from infractions.hygiene import policy_for
from infractions.wiring import build_detectors, detector_loop, overrun_signal
from trust_manager.repository import TrustManager
from notifications.delivery import NotificationDelivery
from notifications.dispatcher import SETTLE, NotificationDispatcher, notification_loop
from visuals.style import heading_for as _heading_for
from notifications.queue import NotificationQueue
from schedule_windows.windows import WindowKind, classify
from system.composition import build_exemption_opening, build_extension_guard, build_rules_and_execution, extension_guard_loop, research_export_loop_for
from system.composition import window_config_from as quiet_config_from
from system.dm_actions import ExemptionDm, HygieneDm, InfractionDm, discord_user_resolver
from system.penalty_notices import penalty_notice_handlers
from system.penalty_policy import make_penalty_engine
from chaster.api_budget import ApiBudget, BudgetedTokenManager, Lane
from chaster.conversation_client import ChasterConversationClient
from tenancy.services import open_platform_services
from system.tenant_factory import SharedServices, TenantFactory, coaching_memory_parts
from system.tenant_loops import TenantLoopSupervisor
from system.tenant_gateway import InvitationNotifier, TenantGateway
from system.lock_pairing import LockPairingService, wearer_account_lookup
from tenancy.admin import TenantAdmin
from tenancy.archive import TenantArchiver
from bot.action_buttons import actions_view
from messaging.channel_service import ChannelPreferenceService
from messaging.chaster_adapter import ChasterMessagingAdapter
from messaging.chaster_loop import run_chaster_chat_loop
from messaging.chaster_poller import ChasterConversationPoller
from messaging.discord_adapter import DiscordMessagingAdapter
from messaging.router import MessageRouter
from messaging.routes import MessageRouteRepository
from system.periodic import periodic_loop
from system.startup import StartupLeaseNotAcquired, on_system_startup

logger = logging.getLogger("ai_coach_keyholder.bot")

from visuals.style import COLORS as _VISUAL_COLORS

# Owner, 2026-11-17: the colour names of visuals/style.py (red, green and blue keep Discord's own shades).
_EMBED_COLOR_BY_NAME = {**{name: discord.Color(value) for name, value in _VISUAL_COLORS.items()},
                        "red": discord.Color.red(), "blue": discord.Color.blue(), "green": discord.Color.green()}


def _build_discord_embed(spec: EmbedSpec) -> discord.Embed:
    """Translates a channel-agnostic EmbedSpec (application/models.py)
    into a real discord.Embed -- the only place in this project that
    does so; application/ itself never imports discord, per its own
    header docstring. An unrecognized color name falls back to the
    default embed color rather than raising -- a cosmetic detail is
    not a reason to fail an otherwise-valid reply."""
    embed = discord.Embed(title=spec.title, description=spec.description, color=_EMBED_COLOR_BY_NAME.get(spec.color))
    for f in spec.fields:
        embed.add_field(name=f.name, value=f.value, inline=False)
    return embed


def _build_discord_card(spec: EmbedSpec, heading: str | None = None):
    """Owner, 2026-11-17: the embed plus its drawn picture (visuals/cards.py) and a heading. A picture that cannot be drawn is left out;
    the card itself still goes."""
    import io
    from messaging.discord_adapter import RichCard
    from visuals.cards import render
    embed = _build_discord_embed(spec)
    files = ()
    png = render(spec.card) if spec.card else None
    if png:
        files = (discord.File(io.BytesIO(png), filename="card.png"),)
        embed.set_image(url="attachment://card.png")
    # D193 (owner, 2026-12-12, about "🏅 Milestone" over a card titled "🏅 Milestone": "Why is it twice?"): no heading line when the card says it already.
    same = heading is not None and heading.strip() == (spec.title or "").strip()
    return RichCard(embed=embed, files=files, content=None if same else heading)


def _styled_delivery(**kwargs):
    """The notification delivery with the cards of visuals/style.py (owner, 2026-11-17)."""
    from visuals.cards import render
    from visuals.style import heading_for, style_for
    return NotificationDelivery(embed_for=_build_discord_embed, rich_for=_build_discord_card, style_for=style_for, heading_for=heading_for,
                                view_for=actions_view, picture_for=render, **kwargs)


class CoachKeyholderBot(discord.Client):
    def __init__(
        self, config: Config, db: Database, clock: Clock, application_service: ApplicationService,
        *, intents: discord.Intents,
    ):
        super().__init__(intents=intents)
        self.config = config
        self.db = db
        self.clock = clock
        self.application_service = application_service
        self._chaster_listener: ChasterCallbackListener | None = None
        # (core, rules_engine, executor, interval_seconds) when the Phase 2/3 periodic cycle is on.
        self.periodic: tuple | None = None
        self.gateway = None                     # system.tenant_gateway.TenantGateway when multi-wearer is on (Phase E3)
        self.invitations = None
        self._invite_task: asyncio.Task | None = None
        self.tenant_supervisor = None           # system.tenant_loops.TenantLoopSupervisor when multi-wearer is on (Phase E2)
        self._tenant_task: asyncio.Task | None = None
        self.platform = None                    # tenancy.services.PlatformServices when ENABLE_MULTI_WEARER (Phase E1)
        self.messaging_router = None            # set by main(): MessageRouter (Phase B)
        self.chaster_chat: tuple | None = None   # (poller, adapter, interval_seconds) when Chaster chat is active
        self._periodic_task: asyncio.Task | None = None
        self._chat_task: asyncio.Task | None = None
        self.research_export = None              # Phase G4: the export coroutine (system.composition.research_export_loop_for) when configured
        self._research_task: asyncio.Task | None = None
        self.penalty_barrier = None              # Phase J2: chaster_execution.penalty_barrier.PenaltyBarrierExecutor, run by the periodic cycle
        self.peer_reviews = None                 # Phase I4: the peer_review.wiring.peer_review_loop coroutine when the watch is active
        self.peer_review_buttons = None          # Phase I4: peer_review.discord_buttons.PeerReviewButtonHandler (owner's one-click decisions)
        self.review_consent_dm = None            # Phase J1: system.review_consent_dm.ReviewConsentDm (owner's consent buttons)
        self.coach_dm = None                     # Phase J3: system.coach_dm.CoachDm (the wearer's Accept / Decline / outcome buttons)
        self._peer_review_task: asyncio.Task | None = None
        self.notifications = None                # notifications.dispatcher.notification_loop coroutine
        self._notification_task: asyncio.Task | None = None
        self.detectors = None                    # infractions.wiring.detector_loop coroutine when a watch is active
        self.model_warmup = None                 # warm_model coroutine: the model is loaded before the first message needs it
        self.chat_model = None                   # D184: the model itself when it can be loaded ahead (Ollama); see on_typing
        self._preloaded_at = float("-inf")
        # D189: a DM waits until they have stopped writing, then everything they sent is handled in order and answered once (application/models.more_follows).
        self._gathered: dict[int, list] = {}
        self._gathering: set[int] = set()
        self._last_in: dict[int, float] = {}
        self._typing_at: dict[int, float] = {}
        self.model_watch = None                  # system.model_watch.ModelWatch.loop: the owner hears when the model is down (owner, 2026-11-25)
        self._detector_task: asyncio.Task | None = None
        self.extension_guard = None              # chaster_execution.extension_guard.extension_guard_loop coroutine
        self.keyholder_inbox = None              # messaging.keyholder_inbox.keyholder_inbox_loop coroutine (owner, 2026-11-13)
        self.update_check = None                 # system.update_check.update_check_loop coroutine (owner, 2026-11-13)
        self.commitment_asks = None              # system.coach_dm.CoachDm.ask_loop coroutine: "Done?" when a commitment's time ends (owner, 2026-11-13)
        self.proof_checks_loop = None            # system.proof_wiring.proof_loop coroutine: proof spot checks (owner, 2026-11-13)
        self.weekly_review_loop = None           # weekly_review.service.WeeklyReview.loop coroutine: Sunday 19:00 review (roadmap slice 5)
        self.recovery_tasks_loop = None          # system.recovery_wiring.recovery_loop coroutine: verified recovery tasks (brat taming B3)
        self.lines_paper_loop = None             # lines.service.LineService.paper_loop coroutine: lines on paper (owner, 2026-11-14)
        self.settings_watch_loop = None          # settings_watch.service.SettingsWatch.loop: changed settings asked about (G4)
        self.opt_outs_loop = None                # opt_outs.service.OptOuts.loop: switch-offs asked about after 24 h while locked (G3)
        self.tamper_watch_loop = None            # tamper_watch.service.TamperWatch.loop: code or history changed outside the bot (owner, 2026-11-16)
        self.health_pattern_loop = None          # system.health_pattern.HealthPattern.loop: the weekly question from the 3rd health use (G2)
        self.temptations_loop = None             # temptations.service.Temptations.loop (owner, 2026-11-16; queue B7)
        self.release_window_loop = None          # release_earning.window.ReleaseWindow.loop (owner, 2026-11-16; queue B3)
        self.protocol_loop = None                # protocol.service.ProtocolLadder via system/protocol_wiring.py (owner, 2026-11-16)
        self.task_board_loop = None              # task_board.service.TaskBoard.loop: the weekly task board (P1, owner 2026-11-15)
        self.self_check_loop = None              # D286: system.self_check.SelfCheck.tick, once a day
        self.corrections_loop = None             # D285: system.fact_check.FactCheck.correct_sent, every two minutes
        self.program = None                      # protocol.service.ProtocolLadder: the owner's one-year program (D299)
        self.obedience_loop = None               # obedience.service.ObedienceTasks.loop coroutine: daily obedience tasks (Q4b)
        self.claude_ops_loop = None              # claude_ops.service.ClaudeOps.loop: Claude's queued commands (owner, 2026-12-01)
        self.health_data = None                  # health_data.service.HealthData (owner, 2026-12-03: Claude enters Apple's Sleep Score)
        self.conversation_starter_loop = None    # D188: system.conversation_starter.ConversationStarter.loop, she writes first once a day
        self.sleep_photo_loop = None             # health_data.sleep_photo.SleepPhoto.loop: the morning Sleep Score question (owner, 2026-12-03)
        self.duolingo_loop = None                # learning.duolingo.DuolingoStreak.loop: the 20:00 reminder (D148)
        self.milestones_loop = None              # milestones.service.Milestones.loop: milestone cards (D116, owner 2026-12-05)
        self.training_only_loop = None           # D255: training_only.service.TrainingOnly.loop
        self.ratchet_loop = None                 # D254: ratchet.service.Ratchet.loop: decides each week
        self.punishments_loop = None             # D253: punishments.service.Punishments.loop: plans a chosen posture
        self.tease_rewards_loop = None           # D252: tease_rewards.service.TeaseRewards.loop: workouts earn tease sessions
        self.evening_summary_loop = None         # D250: evening_summary.service.EveningSummary.loop: the 21:00 summary
        self.effects_loop = None                 # D249: effects.service.EffectsRecord.loop: one effect line per cause
        self.health_break_loop = None            # D290: health_break.service.HealthBreak.loop: its question and its end
        self.gaming_loop = None                  # D248: gaming.service.GamingMode.loop: gaming mode's question and its end
        self.keyholder_activity_loop = None      # system.keyholder_activity.KeyholderActivityWatch.loop (D120, owner 2026-12-05)
        self._extension_guard_task: asyncio.Task | None = None
        self.dm_actions: dict = {}               # scope -> facade behind bot.action_buttons.DmActionButton
        self.exemptions = None                   # exemptions.service.ExemptionService, ticked by the periodic cycle
        self.penalty_notices = None              # system.penalty_notices handlers, registered as outbox consumers
        self.extra_consumers = None              # {name: {event type: handler}}: further outbox consumers, e.g. lines (owner, 2026-11-14)
        # Owner, 2026-11-10: what was sent while the PC was off is handled on start, BEFORE any deadline is judged.
        self._caught_up: asyncio.Event | None = None
        self._replay_started = False
        self._replay_lock = asyncio.Lock()
        self._handled_ids: collections.deque[int] = collections.deque(maxlen=500)   # a message is never answered twice (live + replay)

    async def setup_hook(self) -> None:
        """Called once, on this same event loop, before the websocket
        connects (discord.py's own documented lifecycle -- see
        docs/architecture/chaster_integration_technical_design.md
        Section 9). Starts the Chaster OAuth callback listener IF
        Chaster is fully configured -- CRITICAL: any failure here is
        caught and logged, never allowed to propagate, since an
        uncaught exception in setup_hook() would prevent Discord
        itself from ever connecting. Chaster callback infrastructure
        being unavailable must never take down the whole bot."""
        if self.periodic is not None:
            core, rules_engine, executor, interval, supervision, release_task, check_ins, daily, telemetry = self.periodic
            self._caught_up = self._caught_up or asyncio.Event()
            self._periodic_task = asyncio.create_task(self._after_catch_up(
                periodic_loop(core, str(uuid.uuid4()), self.clock, rules_engine=rules_engine, executor=executor,
                              interval_seconds=interval, supervision=supervision,
                              release_task=release_task, check_ins=check_ins, daily=daily, telemetry=telemetry,
                              penalty_barrier=self.penalty_barrier, exemptions=self.exemptions, penalty_notices=self.penalty_notices,
                              extra_consumers=self.extra_consumers)
            ))
        if self.tenant_supervisor is not None:
            self._tenant_task = asyncio.create_task(self.tenant_supervisor.run(), name="tenant-supervisor")
        if self.invitations is not None:
            self._invite_task = asyncio.create_task(self.invitations.run(), name="tenant-invitations")
        if self.research_export is not None:
            self._research_task = asyncio.create_task(self.research_export, name="research-export")
        if self.peer_reviews is not None:
            self._peer_review_task = asyncio.create_task(self.peer_reviews, name="peer-review-watch")
        if self.notifications is not None:
            self._notification_task = asyncio.create_task(self.notifications, name="notifications")
        if self.detectors is not None:
            self._caught_up = self._caught_up or asyncio.Event()
            self._detector_task = asyncio.create_task(self._after_catch_up(self.detectors), name="detectors")
        if self.extension_guard is not None:
            self._extension_guard_task = asyncio.create_task(self.extension_guard, name="extension-guard")
        if self.model_warmup is not None:
            self._model_warmup_task = asyncio.create_task(self.model_warmup, name="model-warmup")
        if self.model_watch is not None:
            self._model_watch_task = asyncio.create_task(self.model_watch, name="model-watch")
        if self.keyholder_inbox is not None:
            self._keyholder_inbox_task = asyncio.create_task(self.keyholder_inbox, name="keyholder-inbox")
        if self.update_check is not None:
            self._update_check_task = asyncio.create_task(self.update_check, name="update-check")
        if self.commitment_asks is not None:
            self._commitment_ask_task = asyncio.create_task(self.commitment_asks, name="commitment-asks")
        if self.proof_checks_loop is not None:
            self._proof_task = asyncio.create_task(self.proof_checks_loop, name="proof-checks")
        if self.weekly_review_loop is not None:
            self._weekly_review_task = asyncio.create_task(self.weekly_review_loop, name="weekly-review")
        if self.recovery_tasks_loop is not None:
            self._recovery_tasks_task = asyncio.create_task(self.recovery_tasks_loop, name="recovery-tasks")
        if self.lines_paper_loop is not None:
            self._lines_paper_task = asyncio.create_task(self.lines_paper_loop, name="lines-paper")
        if self.obedience_loop is not None:
            self._obedience_task = asyncio.create_task(self.obedience_loop, name="obedience")
        if self.self_check_loop is not None:
            self._self_check_task = asyncio.create_task(self.self_check_loop, name="self-check")
        if self.corrections_loop is not None:
            self._corrections_task = asyncio.create_task(self.corrections_loop, name="corrections")
        if self.claude_ops_loop is not None:
            self._claude_ops_task = asyncio.create_task(self.claude_ops_loop, name="claude-ops")
        if self.task_board_loop is not None:
            self._task_board_task = asyncio.create_task(self.task_board_loop, name="task-board")
        if self.protocol_loop is not None:
            self._protocol_task = asyncio.create_task(self.protocol_loop, name="protocol")
        if self.release_window_loop is not None:
            self._release_window_task = asyncio.create_task(self.release_window_loop, name="release-window")
        if self.temptations_loop is not None:
            self._temptations_task = asyncio.create_task(self.temptations_loop, name="temptations")
        if self.settings_watch_loop is not None:
            self._settings_watch_task = asyncio.create_task(self.settings_watch_loop, name="settings-watch")
        if self.opt_outs_loop is not None:
            self._opt_outs_task = asyncio.create_task(self.opt_outs_loop, name="opt-outs")
        if self.tamper_watch_loop is not None:
            self._tamper_watch_task = asyncio.create_task(self.tamper_watch_loop, name="tamper-watch")
        if self.health_pattern_loop is not None:
            self._health_pattern_task = asyncio.create_task(self.health_pattern_loop, name="health-pattern")
        if self.sleep_photo_loop is not None:
            self._sleep_photo_task = asyncio.create_task(self.sleep_photo_loop, name="sleep-photo")
        if self.conversation_starter_loop is not None:
            self._conversation_starter_task = asyncio.create_task(self.conversation_starter_loop, name="writing-first")
        if self.duolingo_loop is not None:
            self._duolingo_task = asyncio.create_task(self.duolingo_loop, name="duolingo")
        if self.milestones_loop is not None:
            self._milestones_task = asyncio.create_task(self.milestones_loop, name="milestones")
        if self.training_only_loop is not None:
            self._training_only_task = asyncio.create_task(self.training_only_loop, name="training_only")
        if self.ratchet_loop is not None:
            self._ratchet_task = asyncio.create_task(self.ratchet_loop, name="ratchet")
        if self.punishments_loop is not None:
            self._punishments_task = asyncio.create_task(self.punishments_loop, name="punishments")
        if self.tease_rewards_loop is not None:
            self._tease_rewards_task = asyncio.create_task(self.tease_rewards_loop, name="tease-rewards")
        if self.evening_summary_loop is not None:
            self._evening_summary_task = asyncio.create_task(self.evening_summary_loop, name="evening-summary")
        if self.effects_loop is not None:
            self._effects_task = asyncio.create_task(self.effects_loop, name="effects")
        if self.health_break_loop is not None:
            self._health_break_task = asyncio.create_task(self.health_break_loop, name="health-break")
        if self.gaming_loop is not None:
            self._gaming_task = asyncio.create_task(self.gaming_loop, name="gaming")
        if self.keyholder_activity_loop is not None:
            self._keyholder_activity_task = asyncio.create_task(self.keyholder_activity_loop, name="keyholder-activity")
        if self.dm_actions:
            from bot.action_buttons import DmActionButton
            self.add_dynamic_items(DmActionButton)
        if self.peer_review_buttons is not None:
            from peer_review.discord_buttons import PeerReviewDecisionButton
            self.add_dynamic_items(PeerReviewDecisionButton)    # persistent: buttons on older notices keep working after a restart
        if self.review_consent_dm is not None:
            from bot.action_buttons import ReviewConsentButton
            self.add_dynamic_items(ReviewConsentButton)
        if self.coach_dm is not None:
            from bot.action_buttons import CoachButton
            self.add_dynamic_items(CoachButton)
        if self.chaster_chat is not None:
            poller, adapter, interval = self.chaster_chat
            self._chat_task = asyncio.create_task(run_chaster_chat_loop(poller, adapter, interval_seconds=interval))
        if self.application_service.chaster_connections is None or self.application_service.chaster_oauth_client is None:
            logger.info("Chaster is not configured -- callback listener not started.")
            return
        try:
            service = ChasterCallbackService(
                states=self.application_service.chaster_states,
                connections=self.application_service.chaster_connections,
                oauth_client=self.application_service.chaster_oauth_client,
                resolve_identity=build_real_identity_resolver(self.application_service.chaster_oauth_client),
            )

            async def on_callback(state: str | None, code: str | None, error: str | None) -> str:
                outcome = await asyncio.to_thread(
                    service.handle_callback, state=state, code=code, error=error, now=self.clock.now(),
                )
                return outcome.message

            listener = ChasterCallbackListener(
                bind_host=self.config.chaster_callback_bind_host,
                bind_port=self.config.chaster_callback_bind_port,
                on_callback=on_callback,
            )
            await listener.start()
            self._chaster_listener = listener
        except Exception:
            logger.exception(
                "Chaster callback listener failed to start -- Chaster integration is unavailable "
                "this run, but Discord itself is unaffected."
            )
            self._chaster_listener = None

    async def close(self) -> None:
        if self._periodic_task is not None:
            self._periodic_task.cancel()
            self._periodic_task = None
        if self._chat_task is not None:
            self._chat_task.cancel()
            self._chat_task = None
        if self._tenant_task is not None:
            self._tenant_task.cancel()
            self._tenant_task = None
        if self._invite_task is not None:
            self._invite_task.cancel()
            self._invite_task = None
        if self._research_task is not None:
            self._research_task.cancel()
            self._research_task = None
        if self._peer_review_task is not None:
            self._peer_review_task.cancel()
            self._peer_review_task = None
        if self._chaster_listener is not None:
            try:
                await self._chaster_listener.stop()
            except Exception:
                logger.exception("Error stopping the Chaster callback listener during shutdown -- continuing.")
            self._chaster_listener = None
        await super().close()

    async def on_ready(self) -> None:
        logger.info("Logged in as %s (id=%s)", self.user, self.user.id if self.user else "?")
        logger.info("Ready. Listening for direct messages only (Phase 3.1 scope).")
        # Every (re)connection catches up, not only the first: after the PC slept, the process lived on but its session was gone.
        self._replay_started = True
        asyncio.create_task(self._replay_missed_dms(), name="replay-missed-dms")

    async def _after_catch_up(self, coroutine) -> None:
        """Deadlines are judged only after the messages sent meanwhile were read: a reply sent while the bot was off still counts."""
        if self._caught_up is not None:
            try:
                await asyncio.wait_for(self._caught_up.wait(), timeout=REPLAY_WAIT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning("Catching up on missed messages took too long; the timed loops start anyway.")
        await coroutine

    async def _replay_missed_dms(self) -> None:
        """Discord never redelivers a DM sent while the bot was offline. Everything a known user sent after the last message this bot handled
        is handled now, oldest first, at the time it was SENT (a check-in answer before its deadline still counts)."""
        replayed, holding, accounts = 0, False, []
        try:
            await self._replay_lock.acquire()
            holding = True
            # Live, 2026-12-10: with multi-wearer on this was skipped altogether, and a message with only a picture (a Sleep Score or Duolingo
            # screenshot) was never caught up on either path.
            since = self.clock.now() - REPLAY_MAX_AGE
            from messaging.discord_adapter import dm_history_channel
            accounts = await asyncio.to_thread(self._replay_accounts)
            for external_id, last in accounts:
                try:                                                    # one unknown or closed account never stops the others
                    channel = await dm_history_channel(self, int(external_id))
                    missed = []
                    async for message in channel.history(after=discord.Object(id=last), oldest_first=True, limit=REPLAY_MAX_MESSAGES):
                        if (message.author == self.user or message.created_at < since or message.id in self._handled_ids
                                or not ((message.content or "").strip() or _has_picture(message))):
                            continue
                        missed.append((message, message.created_at))
                    await self._handle_batch(missed, late=True)        # D189: answered together, like messages sent in a row
                    replayed += len(missed)
                except Exception as exc:
                    # Bug fix 2026-11-16: a leftover test identity ("123", 2026-10-03) logged this on every restart. An account Discord
                    # does not know has nothing to read; only other failures are worth the log.
                    (logger.debug if type(exc).__name__ == "NotFound" else logger.info)(
                        "No missed messages could be read for one account (%s).", type(exc).__name__)
        except Exception:
            logger.exception("Catching up on messages sent while offline failed; carrying on.")
        finally:
            if holding:
                self._replay_lock.release()
            # D155: always said, also for none: on 2026-12-10 no line at all was the only sign that nothing had been read.
            logger.info("Caught up on %d message(s) sent while the bot was offline (%d account(s) read%s).", replayed, len(accounts),
                        ", through the tenant gateway" if self.gateway is not None else "")
            if self._caught_up is not None:
                self._caught_up.set()

    def _replay_accounts(self) -> list[tuple[str, int]]:
        """(Discord id, the last message of theirs that was handled) for everyone to catch up with. With multi-wearer on, each wearer's last
        message is read from their own database; someone invited or without a handled message yet has nothing to catch up on."""
        if self.gateway is None:
            last = self._last_handled_message_id()
            return [] if last is None else [(external_id, last) for external_id in self._known_discord_ids()]
        from infrastructure.database import Database as TenantCore
        from tenancy.registry import resolve_db_path
        found = []
        for tenant in self.platform.registry.list_tenants():
            if not tenant.discord_id or (not tenant.is_tenant_zero and tenant.status.value == "invited"):
                continue
            try:
                core = None                                             # the owner: the main database
                if not tenant.is_tenant_zero:
                    path = resolve_db_path(tenant, self.platform.tenant_dir)
                    if not path.exists():
                        continue
                    core = TenantCore(path)
                last = self._last_handled_message_id(core)
            except Exception:
                logger.exception("One wearer's last handled message could not be read; nothing is caught up for them.")
                continue
            if last is not None:
                found.append((tenant.discord_id, last))
        return found

    def _last_handled_message_id(self, core=None) -> int | None:
        with (core or self.application_service._core).transaction() as tx:
            rows = tx.fetch_all("SELECT discord_message_id FROM conversation_messages WHERE role = 'user' AND discord_message_id IS NOT NULL "
                                "ORDER BY created_at DESC LIMIT 20")
        ids = [int(r["discord_message_id"]) for r in rows if str(r["discord_message_id"]).isdigit()]
        return max(ids) if ids else None

    def _known_discord_ids(self) -> list[str]:
        with self.application_service._core.transaction() as tx:
            return [r["external_id"] for r in tx.fetch_all("SELECT external_id FROM user_channel_identities WHERE channel = 'discord'")
                    if str(r["external_id"]).isdigit()]

    async def on_typing(self, channel, user, when) -> None:
        """D184: he is writing, so the model is loaded now instead of after his message. Once a minute at most, and only in a DM."""
        model, now = self.chat_model, time.monotonic()
        typing = getattr(self, "_typing_at", None)
        if typing is not None and user != self.user and isinstance(channel, discord.DMChannel):
            typing[getattr(user, "id", 0)] = now                            # D189: they are still writing
        if model is None or user == self.user or not isinstance(channel, discord.DMChannel) or now - self._preloaded_at < 60:
            return
        self._preloaded_at = now
        await asyncio.to_thread(model.preload)

    async def on_raw_typing(self, payload) -> None:
        """D194 (live, 2026-12-12: "Again had to do two messages"): Discord reports typing in a DM whose channel isn't cached only as this raw event, so
        `on_typing` never ran: the wait for a second message (D189) didn't see him typing it, and the model was never loaded while he typed (D184)."""
        me = self.user
        if getattr(payload, "guild_id", None) is not None or me is None or payload.user_id == me.id:
            return
        now = time.monotonic()
        typing = getattr(self, "_typing_at", None)
        if typing is not None:
            typing[payload.user_id] = now
        model = self.chat_model
        if model is None or now - self._preloaded_at < 60:
            return
        self._preloaded_at = now
        await asyncio.to_thread(model.preload)

    async def on_message(self, message: discord.Message) -> None:
        # Ignore the bot's own messages so it doesn't loop on itself.
        if message.author == self.user:
            return

        # DM only, per this phase's explicit scope -- anything sent in
        # a server channel is silently ignored, not processed and not
        # replied to.
        if not isinstance(message.channel, discord.DMChannel):
            return

        await self._gather(message, self.clock.now())

    async def _gather(self, message: discord.Message, received_at) -> None:
        """D189: their messages are handled once they have stopped writing (GATHER_QUIET after the last one, longer while Discord shows them typing, at
        most GATHER_MAX), oldest first; all but the last are marked `more_follows`, so the model answers them together and code answers each."""
        key = message.author.id
        self._gathered.setdefault(key, []).append((message, received_at))
        self._last_in[key] = time.monotonic()
        if key in self._gathering:
            return
        self._gathering.add(key)
        try:
            while self._gathered.get(key):
                first = time.monotonic()
                while True:
                    await asyncio.sleep(GATHER_STEP)
                    now, last = time.monotonic(), self._last_in.get(key, 0.0)
                    typing = self._typing_at.get(key, float("-inf"))
                    still_typing = typing > last and now - typing < TYPING_LASTS
                    if (now - last >= GATHER_QUIET and not still_typing) or now - first >= GATHER_MAX:
                        break
                batch, self._gathered[key] = self._gathered[key], []
                await self._handle_batch(batch)
        finally:
            self._gathering.discard(key)
            self._gathered.pop(key, None)

    async def _handle_batch(self, batch: list, *, late: bool = False) -> None:
        from application.models import more_follows
        for i, (message, received_at) in enumerate(batch):
            token = more_follows.set(i < len(batch) - 1)
            try:
                if self.gateway is not None:
                    await self._on_message_via_gateway(message, received_at=received_at, late=late)
                else:
                    await self._handle_dm(message, received_at=received_at, late=late)
            except Exception:
                logger.exception("A DM of a batch could not be handled; the rest of it is.")
            finally:
                more_follows.reset(token)

    async def _handle_dm(self, message: discord.Message, *, received_at, late: bool = False) -> None:
        if message.id in self._handled_ids:
            return
        self._handled_ids.append(message.id)
        now = received_at

        # Audit logging is best-effort and never blocks the actual
        # conversation -- a failure here must not prevent a reply from
        # being generated or sent (a real gap found while writing this
        # adapter's own tests: the first implementation coupled the
        # incoming-message log with reply generation in one try/except,
        # so a logging failure produced the generic error reply instead
        # of the real one, and the OUTGOING log was unprotected entirely,
        # able to crash the handler after the user had already gotten a
        # reply).
        from application.secret_text import KEPT_INSTEAD, looks_like_secret
        kept = KEPT_INSTEAD if looks_like_secret(message.content) else message.content     # live, 2026-12-05: a pasted token was stored
        self._log_message_best_effort(now, MessageRole.USER, kept, message.channel.id, message.id)

        try:
            incoming = IncomingMessage(
                channel="discord", external_user_id=str(message.author.id),
                text=message.content, received_at=now, external_message_id=str(message.id),
                images=await _dm_images(message) if getattr(self.application_service, "sleep_photo", None) is not None else (),
            )
            # ApplicationService.handle_message() itself never raises
            # (see its own docstring) -- this try/except is a second,
            # independent safety net in case something fails before or
            # after that call, not a substitute for that guarantee.
            # asyncio.to_thread() runs the whole synchronous
            # handle_message() call (including any blocking Ollama HTTP
            # call it may make for Slice 2's own conversational path) on
            # a worker thread -- never on this event loop. Database is
            # safe to call concurrently from multiple threads now (see
            # infrastructure/database.py's own thread-local guard).
            conversation_log("In.", kept, late=late or None, **_picture_details(message, incoming.images))
            async with typing_in(message.channel) as hold:
                outgoing = await asyncio.to_thread(self.application_service.handle_message, incoming)
                if outgoing.held:                                        # D189: answered with their next message
                    conversation_log("Held: answered together with the next message.")
                    return
                reply_text = outgoing.text
                from_model = bool(getattr(outgoing, "from_model", False))     # restored after a restart only when the model wrote it
                if from_model and not late:
                    await hold(reply_text)
            conversation_log("Reply.", reply_text, written_by="model" if from_model else "code",
                             buttons=[a.label for a in outgoing.actions] if outgoing.actions else None)
            reply_embed = _build_discord_embed(outgoing.embed) if outgoing.embed is not None else None
            reply_view = actions_view(outgoing.actions) if outgoing.actions else None      # Phase J1: buttons, if any
            followups = tuple(getattr(outgoing, "followups", ()))
        except Exception:
            logger.exception("Unhandled error processing a DM from user_id=%s", message.author.id)
            reply_text = "Something went wrong handling that. It's been logged."
            reply_embed = reply_view = None
            from_model = False
            followups = ()

        # Whatever state this reply reflects (including any onboarding
        # step transition) was already written by handle_message()
        # above -- write-before-send throughout
        # application/onboarding_service.py specifically so a failure
        # here can never leave persisted state inconsistent with what
        # was (or wasn't) shown to the user. Wrapped, not left to
        # propagate: a transient Discord API failure sending one reply
        # is not a reason to let an unhandled exception surface through
        # discord.py's own event dispatch -- the same "one bad message
        # never crashes the bot" posture this file already applies to
        # audit logging.
        try:
            # When an embed is present, it carries the full reply --
            # .text is still always populated on OutgoingMessage (see
            # its own docstring) but is not sent as separate plain
            # content alongside the embed, to avoid a duplicated
            # message body.
            extra = {"view": reply_view} if reply_view is not None else {}
            if reply_embed is not None:
                sent = await message.channel.send(embed=reply_embed, **extra)
            else:
                sent = await message.channel.send(reply_text, **extra)
        except Exception:
            logger.exception("Failed to send a reply to user_id=%s -- persisted state is unaffected.", message.author.id)
            return

        # Live, 2026-11-13: this path (the owner's, multi-wearer off) logged no `from_model`, so a restart restored nothing at all.
        self._log_message_best_effort(self.clock.now(), MessageRole.ASSISTANT, reply_text, message.channel.id, sent.id, from_model=from_model)
        # Owner, 2026-11-14: a second card (a proposal after a question about an earlier commitment) is its own message with its own buttons.
        for followup in followups:
            try:
                view = actions_view(followup.actions) if followup.actions else None
                extra_sent = await message.channel.send(followup.text, **({"view": view} if view is not None else {}))
            except Exception:
                logger.exception("Failed to send a follow-up card to user_id=%s.", message.author.id)
                break
            conversation_log("Card.", followup.text, buttons=[a.label for a in followup.actions] if followup.actions else None)
            self._log_message_best_effort(self.clock.now(), MessageRole.ASSISTANT, followup.text, message.channel.id, extra_sent.id)

    async def _on_message_via_gateway(self, message: discord.Message, *, received_at=None, late: bool = False) -> None:
        """Multi-wearer path (Phase E3): the gateway picks the tenant; the exchange is stored only in THAT tenant's database
        (never for strangers or invitees). `late`: sent while the bot was offline, handled at the time it was sent (2026-12-10)."""
        if message.id in self._handled_ids:
            return
        self._handled_ids.append(message.id)
        now = received_at or self.clock.now()
        # D151: the pictures too (the Sleep Score and Duolingo screenshots of the owner and of every wearer); before, this path dropped them,
        # so turning multi-wearer on would have stopped his screenshots being read.
        incoming = IncomingMessage(channel="discord", external_user_id=str(message.author.id), text=message.content,
                                   received_at=now, external_message_id=str(message.id), images=await _dm_images(message))
        try:
            async with typing_in(message.channel) as hold:
                reply = await self.gateway.handle(incoming)
                if getattr(reply, "from_model", False) and not late:
                    await hold(reply.text)
        except Exception:
            logger.exception("The tenant gateway failed for a DM.")
            reply = None
        with about_wearer(getattr(reply, "wearer", None)):
            await self._answer_via_gateway(message, incoming, reply, now=now, late=late)

    async def _answer_via_gateway(self, message: discord.Message, incoming: IncomingMessage, reply, *, now, late: bool) -> None:
        text = reply.text if reply is not None else "Something went wrong handling that. It's been logged."
        # Owner, 2026-12-12: no "(You sent this while I was offline)" any more: she answers as at the time it was sent, and it told them the system was down.
        embed = _build_discord_embed(reply.embed) if reply is not None and reply.embed is not None else None
        log_db = reply.log_db if reply is not None else None
        if log_db is not None:
            from application.secret_text import KEPT_INSTEAD, looks_like_secret
            kept = KEPT_INSTEAD if looks_like_secret(message.content) else message.content
            self._log_message_best_effort(now, MessageRole.USER, kept, message.channel.id, message.id, db=log_db)
            # D155: this path wrote nothing to conversation.log, so with multi-wearer on no DM was in it (the owner's neither).
            conversation_log("In.", kept, late=late or None, **_picture_details(message, incoming.images))
        else:
            conversation_log("In, from someone who is not a wearer (or the handling failed); the text is not kept.", late=late or None)
        if reply is not None and reply.held:                             # D189: answered with their next message
            conversation_log("Held: answered together with the next message.")
            return
        conversation_log("Reply.", text, written_by="model" if getattr(reply, "from_model", False) else "code",
                         buttons=[a.label for a in getattr(reply, "actions", ()) or ()] or None)
        actions = tuple(getattr(reply, "actions", ()) or ()) if reply is not None else ()
        view = actions_view(actions) if actions else None
        extra = {"view": view} if view is not None else {}
        try:
            sent = await (message.channel.send(embed=embed, **extra) if embed is not None else message.channel.send(text, **extra))
        except Exception:
            logger.exception("Failed to send a reply through the tenant gateway.")
            return
        if log_db is not None:
            self._log_message_best_effort(self.clock.now(), MessageRole.ASSISTANT, text, message.channel.id, sent.id, db=log_db,
                                          from_model=bool(getattr(reply, "from_model", False)))
        # Owner, 2026-11-14: each further card is its own message with its own buttons, as on the single-wearer path.
        for followup in (tuple(getattr(reply, "followups", ()) or ()) if reply is not None else ()):
            try:
                follow_view = actions_view(followup.actions) if followup.actions else None
                extra_sent = await message.channel.send(followup.text, **({"view": follow_view} if follow_view is not None else {}))
            except Exception:
                logger.exception("Failed to send a follow-up card through the tenant gateway.")
                break
            conversation_log("Card.", followup.text, buttons=[a.label for a in followup.actions] if followup.actions else None)
            if log_db is not None:
                self._log_message_best_effort(self.clock.now(), MessageRole.ASSISTANT, followup.text, message.channel.id, extra_sent.id, db=log_db)

    def _log_message_best_effort(self, created_at, role: MessageRole, content: str, channel_id, message_id, *, db=None,
                                 from_model: bool | None = None) -> None:
        try:
            (db or self.db).save_conversation_message(
                ConversationMessage(
                    created_at=created_at, role=role, content=content,
                    discord_channel_id=str(channel_id), discord_message_id=str(message_id),
                    from_model=from_model if role is MessageRole.ASSISTANT else None,
                )
            )
        except Exception:
            logger.exception("Failed to log a conversation message (role=%s) -- continuing anyway.", role.value)


MAX_DM_IMAGES, MAX_DM_IMAGE_BYTES = 2, 10 * 1024 * 1024


def _picture_details(message, images: tuple[bytes, ...]) -> dict:
    """For conversation.log: how many files came with the message and how many pictures were read from them (a file of another kind, one over
    10 MB or one that could not be downloaded is not read)."""
    attachments = getattr(message, "attachments", None)
    sent = len(attachments) if isinstance(attachments, (list, tuple)) else 0
    return {"files_sent": sent, "pictures_read": len(images)} if sent else {}


def _has_picture(message) -> bool:
    attachments = getattr(message, "attachments", None)
    return isinstance(attachments, (list, tuple)) and any(
        str(getattr(a, "content_type", "") or "").startswith("image/") for a in attachments)


async def _dm_images(message) -> tuple[bytes, ...]:
    """Owner, 2026-12-03 (the morning Sleep Score screenshot): up to two pictures from a DM, each at most 10 MB. A failure is no pictures."""
    out = []
    attachments = getattr(message, "attachments", None)
    if not isinstance(attachments, (list, tuple)):           # discord.py gives a list; anything else carries no pictures
        return ()
    for attachment in list(attachments)[:MAX_DM_IMAGES]:
        if not str(getattr(attachment, "content_type", "") or "").startswith("image/") or (attachment.size or 0) > MAX_DM_IMAGE_BYTES:
            continue
        try:
            out.append(await attachment.read())
        except Exception:
            logger.exception("A DM picture could not be downloaded.")
    return tuple(out)


async def warm_model(model, *, attempts: int = WARMUP_ATTEMPTS, pause_seconds: float = WARMUP_PAUSE_SECONDS) -> bool:
    """Live, 2026-11-12: Ollama starts with the PC like the bot, and the first message after a start waited 30 s for the model to load, timed out and
    got "I can't generate a response". This waits for Ollama, then asks one tiny question so the model is in memory before anyone needs it."""
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
    for _ in range(attempts):
        try:
            ready = await asyncio.to_thread(model.check_ready)
            if ready.reachable and ready.installed:
                request = ModelGenerationRequest(messages=(ModelMessage(role=ModelMessageRole.USER, content="Reply with OK."),), max_output_characters=40)
                await asyncio.to_thread(model.generate, request=request)
                logger.info("The model is loaded and ready.")
                return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("The model is not ready yet (%s); trying again.", type(exc).__name__)
        await asyncio.sleep(pause_seconds)
    logger.warning("The model could not be loaded ahead of time; the first reply may be slow.")
    return False


RELEASE_LINES_REMINDER = "Your release is waiting on your lines: \"{sentence}\" {left} times, by hand on paper, photo in the Chaster task."


async def _every(tick, clock, *, seconds: float) -> None:
    """A small pass of its own, off the event loop; a failure is logged and it goes on."""
    while True:
        await asyncio.sleep(seconds)
        try:
            await asyncio.to_thread(tick, clock.now())
        except Exception:
            logger.exception("A pass failed (%s); it goes on.", getattr(tick, "__qualname__", "?"))


def _remind_release_lines(now, obedience, line_service, queue, user_id) -> None:
    """Owner, 2026-11-25 (proposal 2): once a day, in his free time, while the release waits only on release lines that are not in review; never
    on the day they were assigned (that day had its own message). Never anything about timing."""
    from infrastructure.time_format import parse_iso
    ports = obedience._ports
    row = line_service.get_release_lines_waiting()
    if row is None or not ports.free_time(now):
        return
    day = ports.today(now)
    if ports.today(parse_iso(row["created_at"])) == day:
        return
    left = max(1, int(row["required"]) - int(row["done"] or 0))
    if queue.enqueue(user_id=user_id, kind="lines", dedupe_key=f"lines:release_reminder:{row['id']}:{day.isoformat()}", now=now,
                     text=RELEASE_LINES_REMINDER.format(sentence=row["sentence"], left=left)):
        from infrastructure.decision_log import decision
        decision("release_earning", "Reminded him that the release waits on his lines.", day=day.isoformat())



# D254 (owner's ratchet, step 1 "a stricter tone from your keyholder"): added to the model's context from step 1 on.
RATCHET_TONE = ("Your keyholder has tightened the rules (the ratchet). Be noticeably stricter, colder and more demanding than usual: short "
                "sentences, fewer compliments, no softening, expectations stated as orders. Still never cruel about health, never mocking.")

def build_bot(config: Config, db: Database, clock: Clock, application_service: ApplicationService) -> CoachKeyholderBot:
    intents = discord.Intents.default()
    intents.message_content = True  # required to read message content (privileged intent)
    return CoachKeyholderBot(config, db, clock, application_service, intents=intents)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(wearer)s%(name)s: %(message)s",
    )
    from infrastructure.decision_log import WearerTag
    for handler in logging.getLogger().handlers:             # D155: a line about an additional wearer names their tenant
        handler.addFilter(WearerTag())

    try:
        config = Config.load()
    except ConfigError as e:
        logger.error(str(e))
        raise SystemExit(1) from e

    logging.getLogger("ai_coach_keyholder").setLevel(config.log_level)
    # Owner, 2026-11-16: the bot starts at boot (windows/install_boot_task.ps1); a second copy would answer every DM twice.
    from infrastructure.single_instance import hold_single_instance
    instance_guard = hold_single_instance()
    if instance_guard is None:
        logger.warning("Another copy of the bot is already running on this machine; this one exits.")
        raise SystemExit(0)
    # The decision log (owner, 2026-11-10): logs/decisions.log and logs/release.log, next to bot.log. Never stops the start.
    try:
        from infrastructure.decision_log import install_decision_files
        install_decision_files(Path(__file__).resolve().parents[1] / "logs")
    except Exception:
        logger.exception("The decision log could not be opened; decisions still reach the main log.")
    try:
        from infrastructure.decision_log import log_system_version
        log_system_version(Path(__file__).resolve().parents[1], model=config.ollama_model)
    except Exception:
        logger.exception("The version line could not be written.")

    clock = SystemClock()
    core = CoreDatabase(config.db_path)
    db = Database(config.db_path, backup_retention=config.backup_retention_count, core=core)

    # Migrations (they take care of their own backup before applying, if the DB already exists)
    applied = db.migrate(now=clock.now())
    if applied:
        logger.info("Applied migrations: %s", applied)

    # At most 1 automatic backup per day, even outside migrations
    daily_backup = db.ensure_daily_backup(now=clock.now())
    if daily_backup:
        logger.info("Created daily backup: %s", daily_backup)

    # system_state_machine.md Section 7: on_system_startup() must run
    # BEFORE the Discord bot starts / before the first request is
    # accepted -- this was never actually wired into main() until now
    # (Phase 0-2.x had no adapter calling it at all). process_id is a
    # fresh uuid per process start, sufficient for the startup lease's
    # purpose (distinguishing THIS run from a concurrently-running one).
    # Composition root: Conversation Engine Slice 2's own dependency
    # graph, built here and only here -- ApplicationService never
    # constructs OllamaConversationModel/the buffer/the queue itself
    # (dependency injection, per explicit review decision). Uses the
    # existing OLLAMA_HOST/OLLAMA_MODEL config fields; no new .env/Config
    # fields are introduced for timeouts in this slice (the adapter's
    # own DEFAULT_CONNECT_TIMEOUT_SECONDS/DEFAULT_READ_TIMEOUT_SECONDS
    # bootstrap defaults are used as-is).
    # Owner, 2026-11-28: MODEL_PROVIDER picks a cloud model for other installs; unset, this is Ollama as before.
    from conversation_engine.cloud_adapter import build_conversation_model
    ollama_model = build_conversation_model(config)
    working_memory = InMemoryWorkingMemory(max_exchanges_per_subject=10, max_characters_per_subject=8000, clock=clock.now,
                                           max_age=WORKING_MEMORY_MAX_AGE)
    # A restart no longer wipes the conversation: the last day's stored exchanges are put back (owner, 2026-11-10).
    from datetime import timedelta as _timedelta
    from system.memory_seed import seed_working_memory
    restored = seed_working_memory(working_memory, core, subject_key=config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id,
                                   since=clock.now() - _timedelta(hours=24))
    logger.info("Conversation restored: %d recent exchange(s).", restored)
    conversation_queue = SubjectConversationQueue()

    # Slice D: LockState/TaskRuntime/TaskCatalog are constructed ONCE
    # here, sharing this same `core` -- the identical read-only
    # instances go to both the new context providers below AND to
    # ApplicationService (as explicit DI, not self-construction) --
    # no duplicate state owners, no separate DB connection for the
    # provider graph. Only read-only types cross into the provider
    # graph -- never LockStateAdministration/TaskRuntimeAdministration/
    # TaskCatalogAdministration.
    lock_state = LockState(config.db_path, core=core)
    task_runtime = TaskRuntime(config.db_path, core=core)
    task_catalog = TaskCatalog(config.db_path, core=core)
    context_providers = (
        LockStateContextProvider(lock_state=lock_state),
        ActiveTaskContextProvider(task_runtime=task_runtime, task_catalog=task_catalog),
    )

    # CHASTER-01A: TokenEncryptor/OAuth client are genuinely optional --
    # constructed only if fully configured; a missing/invalid key or
    # incomplete client config disables Chaster (chaster connect
    # replies "not configured") without preventing the bot itself from
    # starting. Never generates a replacement key.
    chaster_connections = None
    chaster_oauth_client = None
    if config.chaster_token_encryption_key:
        try:
            token_encryptor = TokenEncryptor(config.chaster_token_encryption_key)
            chaster_connections = ChasterConnectionRepository(config.db_path, core=core, encryptor=token_encryptor)
        except TokenEncryptorConfigurationError as e:
            logger.error("Chaster token encryption is misconfigured -- Chaster integration disabled: %s", e)
    if config.chaster_client_id and config.chaster_client_secret and config.chaster_redirect_uri:
        chaster_oauth_client = ChasterOAuthClient(
            client_id=config.chaster_client_id, client_secret=config.chaster_client_secret,
            redirect_uri=config.chaster_redirect_uri, scopes=tuple(config.chaster_oauth_scopes.split()) or ("locks",),
        )

    # ONE ChasterTokenManager (and one ChasterLockClient) shared by
    # `chaster status` and the LLM tool, so refreshes are serialised by
    # the same per-user lock. The read-only Chaster tool is attached
    # only when explicitly enabled AND Chaster is fully configured.
    chaster_token_manager = None
    chaster_lock_client = ChasterLockClient()
    tool_executor = None
    if chaster_connections is not None and chaster_oauth_client is not None:
        chaster_token_manager = ChasterTokenManager(connections=chaster_connections, oauth_client=chaster_oauth_client)
        if config.chaster_llm_tools_enabled:
            tool_executor = ChasterToolExecutor(token_manager=chaster_token_manager, lock_client=chaster_lock_client)
            logger.info("Chaster LLM tool enabled (read-only get_chaster_status).")
    # D122 (owner, 2026-12-05, "Own account + permissions"): one Chaster account. Adjusts the config before anything below is built.
    from system.single_account import apply as apply_single_account
    for note in apply_single_account(config, core, chaster_connections):
        (logger.warning if "NOT active" in note or "problem" in note else logger.info)(note)
    if config.chaster_llm_tools_enabled and tool_executor is None:
        # Loud, because the failure mode is otherwise silent: every
        # message goes to the plain model path and no embed is built.
        logger.warning(
            "CHASTER_LLM_TOOLS_ENABLED is true but the Chaster tool is NOT active: Chaster is not fully "
            "configured (needs CHASTER_TOKEN_ENCRYPTION_KEY, CHASTER_CLIENT_ID, CHASTER_CLIENT_SECRET "
            "and CHASTER_REDIRECT_URI). Lock questions will go to the plain model path.",
        )
    elif not config.chaster_llm_tools_enabled:
        logger.info("Chaster LLM tool disabled (set CHASTER_LLM_TOOLS_ENABLED=true to enable).")

    # Phase 2/3 composition (system/composition.py). Built after the Chaster
    # objects exist because the lock snapshot and the executor need them. All of
    # it is OFF unless explicitly enabled; startup reconciliation still runs
    # BEFORE the bot accepts any request (bot.run is below).
    platform = None
    if config.enable_multi_wearer:
        # Phase E1: the platform layer (registry, router, global halt). The single keyholder Chaster connection stays in tenant zero's database.
        platform = open_platform_services(
            platform_db_path=config.platform_db_path or (config.db_path.parent / "platform.sqlite"), main_db_path=config.db_path,
            main_core=core, owner_user_id=config.owner_user_id, clock=clock, cap=config.tenant_cap)
        platform.keyholder_token_manager = chaster_token_manager
        for note in platform.notes:
            logger.info(note)
    # Phase E5: one shared request budget for the keyholder (bot) account. Background traffic (observation, searches, chat) waits for room;
    # an already-decided lock action (essential lane) is never refused, only counted.
    background_tokens = essential_tokens = None
    if platform is not None and chaster_token_manager is not None:
        api_budget = ApiBudget(requests_per_minute=config.chaster_api_budget_per_minute)
        background_tokens = BudgetedTokenManager(chaster_token_manager, api_budget,
                                                 account_user_id=config.chaster_execution_keyholder_user_id, lane=Lane.BACKGROUND)
        essential_tokens = BudgetedTokenManager(chaster_token_manager, api_budget,
                                                account_user_id=config.chaster_execution_keyholder_user_id, lane=Lane.ESSENTIAL)
        logger.info("Shared Chaster request budget: %d per minute for the keyholder account.", api_budget.limit)
    chat_tokens = background_tokens or chaster_token_manager
    check_in_sender = DiscordCheckInSender(config.db_path, core=core)
    notification_queue = NotificationQueue(config.db_path, core=core)

    def check_in_complete(system_prompt: str, user_message: str) -> str:
        # The language model is used ONLY as a rubric classifier here (supervision/checkin_evaluator.py). Deterministic, like the judges: the same
        # answer always gets the same verdict, since an INSUFFICIENT one costs Trust.
        return ollama_model.generate(request=ModelGenerationRequest(
            messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=system_prompt),
                      ModelMessage(role=ModelMessageRole.USER, content=user_message)),
            max_output_characters=200, deterministic=True,
        ))

    wiring = build_rules_and_execution(
        config, core, connections=chaster_connections, oauth_client=chaster_oauth_client,
        lock_client=chaster_lock_client, token_manager=chaster_token_manager,
        check_in_sender=check_in_sender, check_in_complete=check_in_complete,
        keyholder_token_manager=essential_tokens,
        halt_source=platform.halt if platform is not None else None, notifications=notification_queue,
    )
    if platform is not None and getattr(wiring, "owner_lock", None) is not None:
        wiring.owner_lock.wearer_of = platform.registry.find_by_chaster_account      # D156: whose lock it is, when it isn't the owner's
    if wiring.release_engine is not None:
        # The only release datum the model ever sees: a coarse enum (never a time).
        context_providers = context_providers + (ReleasePhaseContextProvider(get_phase=wiring.release_phase),)
    for note in wiring.notes:
        (logger.warning if "NOT active" in note else logger.info)(note)

    with core.transaction() as tx:                  # audit 2026-11-30: read before startup re-takes the lease, or the gap is seconds
        _last_alive = tx.fetch_one("SELECT acquired_at FROM system_startup_lease WHERE id = 1")
    _booted_at = clock.now()
    try:
        # Review 2026-11-30: no drain here. This registry has no lines and no penalty notices, and a drained event is marked published, so
        # a withdrawal or a window start that waited for the restart reached neither. The first periodic cycle (every consumer) drains it.
        on_system_startup(core, str(uuid.uuid4()), clock, wiring.rules_engine, wiring.supervision,
                          release_task=wiring.release_task, drain_outbox=False)
    except StartupLeaseNotAcquired:
        logger.error("Another instance is already performing startup reconciliation. Exiting.")
        raise SystemExit(1)

    read_opening = None
    context_providers = context_providers + (IronContractContextProvider(is_locked=wiring.iron_contract.locked_for_context),)
    if getattr(wiring, "held_lock", None) is not None:          # bug fix 2026-11-16: "You're not literally locked"
        from conversation_engine.context_providers.held_lock_provider import HeldLockContextProvider
        from system.self_report_wiring import last_release_reader, opening_reader
        read_opening = opening_reader(config, core)
        context_providers = context_providers + (HeldLockContextProvider(get_latest=wiring.held_lock, opening=read_opening,
                                                                          last_release=last_release_reader(config, core)),)
    # D243 (live, 2026-12-19: "I don't keep a count of your lines here"): the lines he owes, read-only, so the model never denies them.
    from conversation_engine.context_providers.lines_owed_provider import LinesOwedContextProvider
    from lines.service import get_lines_owed
    context_providers = context_providers + (LinesOwedContextProvider(read=lambda user_id, c=core: get_lines_owed(c, user_id)),)
    if wiring.check_ins is not None:
        from conversation_engine.context_providers.check_ins_provider import CheckInsTodayContextProvider      # D293
        context_providers = context_providers + (CheckInsTodayContextProvider(read=wiring.check_ins.today_text),)
    coaching, conditioning, memory_provider, memory_sink = coaching_memory_parts(config, config.db_path, core, coach=config.enable_coach)
    if memory_provider is not None:
        context_providers = context_providers + (memory_provider,)
    # Phase J3: goal and commitment proposals. Off unless ENABLE_COACH; the single wearer only, tenants are not wired (system/coach_dm.py).
    from conversation_engine.context_providers.coach_provider import CoachContextProvider
    from system.coach_dm import active_task_reader, build_coach, goal_targets_frozen
    from system.composition import window_config_from
    coach_dm = build_coach(config, core, clock=clock, targets_frozen=goal_targets_frozen(wiring.iron_contract), paused=wiring.vacation.is_paused,
                           today=lambda now, cfg=window_config_from(config): cfg.local(now).date(), local_now=lambda now, cfg=window_config_from(config): cfg.local(now),
                           active_task=active_task_reader(task_runtime, task_catalog), memory=coaching,
                           day_bounds=lambda d, cfg=window_config_from(config): (cfg.to_utc(d, dt_time(0, 0)), cfg.to_utc(d + timedelta(days=1), dt_time(0, 0))),
                           to_utc=window_config_from(config).to_utc,
                           quiet=(window_config_from(config).quiet_start, window_config_from(config).quiet_end),
                           ) if config.enable_coach else None
    # Owner, 2026-11-12: the model knows the detector questions it was asked about ("What about my incident?" got "No report from you yet").
    from conversation_engine.context_providers.detector_questions_provider import DetectorQuestionsContextProvider
    from infractions.signals import get_recent_questions
    context_providers = context_providers + (DetectorQuestionsContextProvider(
        read=lambda user_id, now, cfg=window_config_from(config): get_recent_questions(core, user_id, now, local=cfg.local)),)
    # Bug fix 2026-11-15: "The task is done" got praise for a workout; the model now sees today's tasks and where each stands (read-only).
    from conversation_engine.context_providers.obedience_today_provider import ObedienceTodayContextProvider
    from obedience.service import get_obedience_today
    from system.protocol_wiring import build_address_provider          # owner, 2026-11-16 (A3): how he is addressed, tone only
    context_providers = context_providers + (build_address_provider(core),)
    _todays_tasks = (lambda user_id, now, cfg=window_config_from(config): get_obedience_today(core, user_id, cfg.local(now).date().isoformat(),
                                                                                                      lambda at: cfg.local(at).strftime("%H:%M")))
    context_providers = context_providers + (ObedienceTodayContextProvider(read=_todays_tasks),)
    if coach_dm is not None:
        context_providers = context_providers + (CoachContextProvider(read=coach_dm.context),)
        if wiring.check_ins is not None:
            wiring.check_ins.prompt_suffix = coach_dm.prompt_suffix
        warning = coach_dm.check_ready(ollama_model)
        logger.warning(warning) if warning else logger.info("The coach is active.")
    conversation_engine = ConversationEngine(
        model=ollama_model, working_memory_reader=working_memory, working_memory_writer=working_memory,
        structured_output=config.conversation_structured_output, structured_sink=memory_sink,
        runtime_sink=wiring.telemetry_buffer.record,
        queue=conversation_queue, providers=context_providers, tool_executor=tool_executor, coach=coach_dm,
    )

    # Chaster chat (Phase C): off unless ENABLE_CHASTER_MESSAGING; every user must also opt in with `channel chaster`.
    message_routes = MessageRouteRepository(config.db_path, core=core)
    chat_client = ChasterConversationClient()
    from messaging.by_hand import HandWritten
    chat_client.ledger = HandWritten(core)                                 # D306: when the owner wrote to a wearer himself
    chat_ready = bool(config.enable_chaster_messaging and chaster_connections is not None and chaster_token_manager is not None
                      and config.chaster_execution_keyholder_user_id)
    if config.enable_chaster_messaging and not chat_ready:
        logger.warning("ENABLE_CHASTER_MESSAGING is true but Chaster chat is NOT active: it needs Chaster fully configured and "
                       "CHASTER_EXECUTION_KEYHOLDER_USER_ID (the bot account).")
    # Owner, 2026-11-28: "use the keyholder account to dm ... to the account that has the lock". His only Chaster connection is the
    # keyholder account itself, so for him the other side of the chat is his own wearer account (OWNER_CHASTER_ACCOUNT_ID, else the
    # wearer last seen on his lock), never the keyholder account's own id.
    def _chat_account_of(user_id: str, _cfg=config) -> str | None:
        own = chaster_connections.get(user_id) if chaster_connections is not None else None
        bot_conn = chaster_connections.get(_cfg.chaster_execution_keyholder_user_id) if chaster_connections is not None else None
        own_id = own.chaster_account_id if own is not None else None
        if own_id and (bot_conn is None or own_id != bot_conn.chaster_account_id):
            return own_id
        if getattr(_cfg, "owner_chaster_account_id", None):
            return _cfg.owner_chaster_account_id
        with core.transaction() as tx:
            row = tx.fetch_one("SELECT wearer_chaster_id FROM managed_lock_observations WHERE outcome = 'observed' AND wearer_chaster_id IS NOT NULL "
                               "ORDER BY fetched_at DESC, rowid DESC LIMIT 1")
        return row["wearer_chaster_id"] if row is not None else None

    channel_service = ChannelPreferenceService(
        routes=message_routes, connections=chaster_connections, token_manager=chat_tokens, client=chat_client,
        bot_user_id=config.chaster_execution_keyholder_user_id, chaster_messaging_enabled=chat_ready, chaster_account_of=_chat_account_of)
    # Owner, 2026-11-13: nobody reads the keyholder account, so new Chaster messages to it are forwarded to the owner's DM (forward only).
    keyholder_inbox_coro = None
    if chat_ready and config.owner_user_id:
        from messaging.keyholder_inbox import INBOX_POLL_SECONDS, KeyholderInboxWatch, keyholder_inbox_loop
        kh_user = config.chaster_execution_keyholder_user_id

        def own_account(repo=chaster_connections, user=kh_user):
            connection = repo.get(user)
            return connection.chaster_account_id if connection is not None else None

        inbox = KeyholderInboxWatch(core, tokens=chat_tokens, client=chat_client, keyholder_user_id=kh_user, own_account_id=own_account,
                                    owner_account_id=getattr(config, "owner_chaster_account_id", None),
                                    notify=lambda key, text, actions=(): notification_queue.enqueue(
                                        user_id=config.owner_user_id, kind="keyholder_inbox", dedupe_key=key, text=text, now=clock.now(),
                                        actions=tuple(actions), immediate=bool(actions)))
        # Owner, 2026-11-28: with other wearers joining over Chaster, the inbox is read every minute (a request and an `accept` wait less).
        keyholder_inbox_coro = keyholder_inbox_loop(inbox, clock, interval_seconds=60 if config.enable_multi_wearer else INBOX_POLL_SECONDS)
        logger.info("Keyholder inbox watch enabled: new Chaster messages to the keyholder account are forwarded to the owner.")

    # Phase J1 slice 2: the owner's community review consent overview + buttons (the only bot-side door to the extension service).
    from system.review_consent_dm import build_review_consent_dm, render_overview
    from peer_review.wiring import owner_discord_id
    review_consent_dm = build_review_consent_dm(config, core, token_manager=chaster_token_manager, lock_client=chaster_lock_client,
                                                connections=chaster_connections,
                                                owner_discord_id=owner_discord_id(core, config.owner_user_id), clock=clock)
    exemption_dm = exemption_reply = None
    resolve_user = discord_user_resolver(core)
    if config.enable_exemptions and config.owner_user_id:
        wearer = config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id
        exemption_opening = build_exemption_opening(config, core, token_manager=essential_tokens or chaster_token_manager, lock_client=chaster_lock_client,
                                                    halt_source=platform.halt if platform is not None else None, clock=clock,
                                                    owner_lock=getattr(wiring, "owner_lock", None))
        logger.info("Exemptions enabled: %s.", ("an approval opens the owner's recognised lock" if getattr(exemption_opening, "_resolver", None) is not None
                                                else f"an approval opens lock {exemption_opening._fixed_lock_id}") if exemption_opening is not None
                    else "no lock configured, an approval opens nothing")
        def hygiene_allowance(trust=TrustManager(config.db_path, core=core), domain=config.hygiene_trust_domain or "hygiene"):
            state = trust.get_domain_state(domain)           # no domain yet: the lowest tier, the design's own default
            from ratchet.service import get_ratchet_level
            policy = policy_for(float(state.score) if state is not None else 0.0, get_ratchet_level(core, wearer))   # D254: steps 7, 8
            return policy.breaks_per_week, policy.session_minutes

        exemption_dm = ExemptionDm(ExemptionService(config.db_path, core=core, owner_user_id=config.owner_user_id, penalties=make_penalty_engine(core), opening=exemption_opening,
                                                    hygiene_allowance=hygiene_allowance),
                                   resolve_user=resolve_user, now=clock.now)
        if read_opening is not None:
            read_opening.chaster = exemption_dm.service.read_overdue_opening       # D291
        from system.partner_wiring import wire_partner          # owner, 2026-11-29: a release with a partner (D69)
        wire_partner(exemption_dm.service)
        # D257 (owner, 2026-12-20): a non-health exemption waits for an open photo check-in's picture.
        exemption_dm.service.photo_waiting = lambda uid, now, w=wiring: (getattr(w, "check_ins", None) is not None
                                                                         and uid == w.check_ins.user_id and w.check_ins.photo_waiting(now))

        def exemption_reply(user_id, text, now):
            if user_id != wearer:
                return None
            if is_hygiene_request(text):
                return exemption_dm.service.start_hygiene(user_id, now)
            if is_partner_request(text):                # owner, 2026-11-29: a release with a partner
                return exemption_dm.service.start_partner(user_id, now)
            from exemptions.service import gives_own_reason, is_extension_request
            if is_extension_request(text) or is_exemption_request(text):     # D212: more time while one runs, in plain words
                longer = exemption_dm.service.ask_longer(user_id, text, now)
                if longer is not None:
                    return longer
            if not is_exemption_request(text):
                return None
            try:                                        # owner, 2026-11-15: the reason he already gave counts (this message and the last 15 minutes)
                # Live, 2026-12-01: only when this message has no reason of its own (a confession 8 minutes earlier became the "reason").
                earlier = [] if gives_own_reason(text) else [t for t in db.get_user_texts_since(now - timedelta(minutes=15)) if t != text][-3:]
            except Exception:
                logger.exception("What he wrote just before could not be read; only this message counts as the reason.")
                earlier = []
            return exemption_dm.service.start(user_id, now, said="\n".join([*earlier, text]))
    application_service = ApplicationService(
        config.db_path, core=core, conversation_engine=conversation_engine,
        lock_state=lock_state, task_runtime=task_runtime, task_catalog=task_catalog,
        chaster_connections=chaster_connections, chaster_oauth_client=chaster_oauth_client,
        chaster_token_manager=chaster_token_manager,
        check_in_listener=(wiring.check_ins.on_user_message if wiring.check_ins is not None else None),
        channel_service=channel_service, coaching_memory=coaching, conditioning=conditioning,
        telemetry=wiring.telemetry_store, research=wiring.research_preferences, iron_contract=wiring.iron_contract, vacation=wiring.vacation,
        owner_user_id=config.owner_user_id,
        review_consent_reply=(lambda: render_overview(review_consent_dm.overview())) if review_consent_dm is not None else None,
        coach=coach_dm, exemption_reply=exemption_reply, clock=clock,
    )
    bot = build_bot(config, db, clock, application_service)
    if getattr(wiring, "held_lock", None) is not None:          # bug fix 2026-11-16: his lock as its keyholder sees it
        application_service.held_lock = wiring.held_lock
        _held_cfg = window_config_from(config)
        application_service.held_lock_clock = lambda at, c=_held_cfg: c.local(at).strftime("%d %b %H:%M")
    # Proposal A (owner, 2026-11-16): "what is holding my release?" is answered from the release engine's own vetoes, not by the model.
    _rt = getattr(wiring, "release_task", None)
    if _rt is not None and getattr(wiring, "supervision", None) is not None and hasattr(_rt, "holds"):
        from system.release_status import ReleaseStatus
        from training_only.service import get_training_only_running as _no_lock_runs
        application_service.release_status = ReleaseStatus(
            user_id=_rt.user_id, holds=_rt.holds, supervision_domains=wiring.supervision.get_active_domains,
            supervision_end=wiring.supervision.get_estimated_end, window_config=window_config_from(config),
            # Owner, 2026-12-06: supervision asks one photo a day when photo check-ins are on (read when asked).
            photo_mode=lambda w=wiring: getattr(w, "check_ins", None) is not None and w.check_ins.photos_on(),
            resting=lambda now, a=application_service: (hb := getattr(a, "health_break", None)) is not None and hb.is_on(now),                  # D292
            unlocked=lambda now: _no_lock_runs(core, _rt.user_id),                                                                      # D316
            token_day=lambda w=wiring: w.daily.get_expected_release_token_day() if getattr(w, "daily", None) is not None else None,       # D181
            token_day_if_missed=lambda training, w=wiring: (w.daily.get_token_day_if_missed(training=training)
                                                             if getattr(w, "daily", None) is not None else (None, None)),
            token_waits_for=lambda w=wiring: w.daily.get_token_waits_for(clock.now()) if getattr(w, "daily", None) is not None else None).answer      # D273
    if _rt is not None and getattr(_rt, "offers", None) is not None:        # D279 (owner, 2026-12-23): he starts a due release himself
        from system.dm_actions import ObedienceDm
        application_service.release_status = _rt.offers.in_words(application_service.release_status)
        bot.dm_actions["release"] = ObedienceDm(_rt.offers, resolve_user=resolve_user, now=clock.now)
        _allowed = _rt.offers.busy
        _rt.offers.busy = lambda now, b=bot, u=_rt.user_id: _allowed(now) or (b.exemptions is not None and b.exemptions.in_force_kind(u) is not None)
    from features.service import Features
    features = Features(core)                     # owner, 2026-11-16: per-wearer feature switches (`features`, `<feature> off|on`)
    # Owner, 2026-11-25: `schedule`: his own end of the school day per weekday (schedule_settings/).
    from schedule_settings.service import ScheduleSettings
    _sched_cfg = window_config_from(config)

    def _end_fits(end, c=_sched_cfg, room=config.unlock_window_max_offset_minutes):
        if not c.work_start < end:
            return f"That's before your day starts ({c.work_start.strftime('%H:%M')})."
        if end.hour * 60 + end.minute + room >= c.quiet_start.hour * 60 + c.quiet_start.minute:
            return "That's too late in the day: the evening has to leave room before quiet hours."
        return None

    schedule = ScheduleSettings(core, db_path=config.db_path, user_id=config.check_in_user_id or config.owner_user_id,
                                default_end=_sched_cfg.work_end, valid=_end_fits)
    schedule.today = lambda now, c=_sched_cfg: c.local(now).date()
    # Owner, 2026-11-25 ("Schedule it yourself"): his timetable, home at 15:00 on Mon/Thu/Fri and at 17:00 on Tue/Wed. Only his own database
    # and only days with nothing set yet, so a later `schedule` change of his always stands. These one-offs about HIS days and HIS locks run
    # on his own install only (system/his_install.py, 2026-12-05): another person's computer never gets them.
    from system.his_install import is_his_install
    _his = is_his_install(config.owner_user_id)
    if _his:
        try:
            from datetime import time as _t
            schedule.seed({0: _t(15, 0), 3: _t(15, 0), 4: _t(15, 0), 1: _t(17, 0), 2: _t(17, 0)}, clock.now())
            # Owner, 2026-11-28: "On weekends I wake up usually at 10 am" -> "Yes, quiet until 10:00".
            schedule.seed_quiet({5: _t(10, 0), 6: _t(10, 0)}, clock.now())
            # D151: his week as it was hard-coded (D110 PE Wed/Fri, D136 no task Tue, D137 optional Mon/Thu); `schedule pe|no task|optional`.
            schedule.seed_week({"pe": {2, 4}, "no_task": {1}, "optional": {0, 3}}, clock.now())
        except Exception:
            logger.exception("His school-day ends could not be set; WORKDAY_END applies.")
    # Owner, 2026-11-28: "a higher initial timer ... when the system picks it up and freezes it, it would also set the timer to 0" (and "This
    # lock too": the lock he put on that morning, first seen after 08:30 UTC). His own release tick only.
    if _his and getattr(wiring, "release_task", None) is not None:
        from datetime import datetime as _dt, timezone as _tz
        wiring.release_task.zero_time_from = _dt(2026, 11, 28, 8, 30, tzinfo=_tz.utc)
    # Owner, 2026-11-28 ("Take it back"): his lock ended on 25 Nov evening while the PC was off, and 26 and 27 Nov were evaluated as locked
    # days (D58). Once, in his own database only: those two days become paused days and their progress comes off the pool.
    if _his and getattr(wiring, "daily", None) is not None:
        try:
            from datetime import date as _d
            wiring.daily.correct_as_paused([_d(2026, 11, 26), _d(2026, 11, 27)], reason="unlocked: the lock ended 2026-11-25 while the bot was off",
                                           now=clock.now())
        except Exception:
            logger.exception("The 26-27 Nov correction could not be made.")
    application_service.features_command = (lambda user_id, text, now, f=features.command, s=schedule.command:
                                            f(user_id, text, now) or s(user_id, text, now))
    bot.model_warmup = warm_model(ollama_model)
    bot.chat_model = ollama_model if callable(getattr(ollama_model, "preload", None)) else None
    # Owner, 2026-11-25: Ollama was broken for 9.5 hours and nobody knew. The watch restarts it once if it isn't running and tells him.
    from conversation_engine.ollama_adapter import model_paused
    from system.model_watch import ModelWatch, start_ollama_task

    def _probe(model=ollama_model) -> bool:
        from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
        ready = model.check_ready()
        if not (ready.reachable and ready.installed):
            return False
        model.generate(request=ModelGenerationRequest(messages=(ModelMessage(role=ModelMessageRole.USER, content="Reply with OK."),),
                                                      max_output_characters=40))
        return True

    bot.model_watch = ModelWatch(
        probe=_probe, paused=model_paused, restart=start_ollama_task if (config.model_provider or "ollama") == "ollama" else (lambda: False),
        notify=lambda key, text: notification_queue.enqueue(user_id=config.owner_user_id, kind="model_health", dedupe_key=key, text=text,
                                                            now=clock.now())).loop(clock)
    bot.dm_actions["lock_report"] = application_service
    if exemption_dm is not None:
        bot.dm_actions["exemption"] = exemption_dm
        bot.exemptions = exemption_dm.service
    bot.review_consent_dm = review_consent_dm
    bot.coach_dm = coach_dm
    if coach_dm is not None:
        bot.commitment_asks = coach_dm.ask_loop()
    check_in_sender.attach(bot)
    if platform is not None:
        # Phase E2: every ACTIVE wearer runs as an isolated tenant (own database, own staggered loop); tenant zero keeps the loop above.
        def tenant_check_in_sender(path, tenant_core):
            sender = DiscordCheckInSender(path, core=tenant_core)
            sender.attach(bot)
            return sender

        def _about_a_wearer(key: str, text: str) -> None:           # D159: what only he can do by hand, with the keyholder account
            if config.owner_user_id:
                notification_queue.enqueue(user_id=config.owner_user_id, kind="wearer", dedupe_key=f"wearer:{key}", text=text, now=clock.now())

        shared = SharedServices(
            config=config, clock=clock, model=ollama_model, oauth_client=chaster_oauth_client, lock_client=chaster_lock_client,
            keyholder_connections=chaster_connections, keyholder_token_manager=essential_tokens or chaster_token_manager,
            platform_halt=platform.halt, keyholder_background_tokens=background_tokens,
            chat_enabled=config.enable_chaster_messaging, conversation_client=chat_client,
            check_in_sender_factory=tenant_check_in_sender, check_in_complete=check_in_complete,
            notification_delivery_factory=lambda wearer_id, discord_id, **chaster: _styled_delivery(
                discord=discord_adapter, discord_id_for=lambda user_id, w=wearer_id, d=discord_id: d if user_id == w else None, **chaster),
            notify_owner=_about_a_wearer,
            discord_app_id=lambda: str(bot.application_id or (bot.user.id if bot.user else "")) or None)
        bot.tenant_supervisor = TenantLoopSupervisor(
            registry=platform.registry, factory=TenantFactory(registry=platform.registry, shared=shared, tenant_dir=platform.tenant_dir),
            interval_seconds=config.chaster_execution_interval_seconds,
            archiver=TenantArchiver(registry=platform.registry, tenant_dir=platform.tenant_dir, clock=clock))
    # Messaging layer (Phase B): the Discord adapter shares the bot's client; the router picks the channel from the stored
    # preference (Discord unless a user has a route). Chaster delivery arrives with phase C.
    bot.platform = platform
    discord_adapter = DiscordMessagingAdapter()
    discord_adapter.attach(bot)
    adapters = [discord_adapter]
    if chat_ready:
        # The Chaster channel in full (owner, 2026-11-15/28: "a message from the wearer's own Chaster account may do everything a Discord DM
        # can"). The poll hands on only messages sent by the account paired with the route's user; a typed answer presses that option, anything
        # else is handled like a Discord DM. Buttons in the reply become numbered options.
        from messaging.typed_actions import ActionDispatcher, TypedActions
        typed_actions = TypedActions(core)
        action_dispatcher = ActionDispatcher(lambda: getattr(bot, "dm_actions", {}), lambda: getattr(bot, "coach_dm", None))

        def _chaster_turn(unified):
            from messaging.chaster_log import log_chaster_exchange
            from messaging.chaster_reply import chaster_reply
            from visuals.cards import render
            user_id, text, message_id, now = unified.user_id, unified.content, (unified.raw_payload or {}).get("chaster_message_id"), clock.now()
            picked = typed_actions.match(user_id, text, now)
            images, sent = () if picked is not None else chaster_adapter.fetch_pictures(unified), len(unified.pictures)
            out = (action_dispatcher.press(user_id, picked) if picked is not None
                   else application_service.handle_message_as(user_id, text, now, external_message_id=message_id, images=images, pictures_unread=sent - len(images)))
            # D117: the follow-ups and their buttons in the same message, the cards as pictures.
            reply = chaster_reply(out, typed=typed_actions, user_id=user_id, now=now, picture_for=render)
            log_chaster_exchange(db, now=now, text=text, reply=reply.text if reply else None, conversation_id=None, message_id=message_id, pictures=sent)
            return reply

        async def chaster_handler(unified):
            return await asyncio.to_thread(_chaster_turn, unified)

        chaster_adapter = ChasterMessagingAdapter(
            token_manager=chat_tokens, client=chat_client, connections=chaster_connections,
            bot_user_id=config.chaster_execution_keyholder_user_id, clock=clock, handler=chaster_handler)
        adapters.append(chaster_adapter)
        bot.chaster_chat = (ChasterConversationPoller(
            config.db_path, core=core, routes=message_routes, connections=chaster_connections,
            token_manager=chat_tokens, client=chat_client, adapter=chaster_adapter,
            bot_user_id=config.chaster_execution_keyholder_user_id, clock=clock, chaster_account_of=_chat_account_of), chaster_adapter,
            config.chaster_chat_poll_seconds)
        logger.info("Chaster chat channel enabled (opt-in per user; inbound by polling).")
    # A user whose preferred channel is unavailable still gets the message on Discord.
    bot.messaging_router = MessageRouter(routes=message_routes, adapters=adapters, fallback_to_discord=True)
    if chat_ready:
        # The Chaster channel in full (owner, 2026-11-28): a check-in prompt follows the user's channel too.
        from messaging.models import ChannelType as _Ch

        def _checkin_on_chaster(user_id: str, text: str, _r=bot.messaging_router):
            if _r.channel_for(user_id) is not _Ch.CHASTER:
                return None
            return _r.send_blocking(user_id, text, loop=bot.loop)

        check_in_sender.chaster_send = _checkin_on_chaster
    if platform is not None and bot.tenant_supervisor is not None:
        # Phase E3: every DM goes through the tenant gateway (routing by author, invitations, wearer safety commands).
        lock_pairing = LockPairingService(
            registry=platform.registry, lock_client=chaster_lock_client, keyholder_tokens=chaster_token_manager,
            keyholder_connections=chaster_connections, keyholder_user_id=config.chaster_execution_keyholder_user_id, clock=clock,
            wearer_account_of=wearer_account_lookup(platform.tenant_dir))
        if getattr(wiring, "owner_lock", None) is not None:
            wiring.owner_lock.pair_proven = lock_pairing.pair_proven             # D158: a wearer's own lock is paired by itself
        bot.gateway = TenantGateway(
            registry=platform.registry, supervisor=bot.tenant_supervisor,
            admin=TenantAdmin(registry=platform.registry, halt=platform.halt, owner_user_id=config.owner_user_id, clock=clock),
            owner_user_id=config.owner_user_id, tenant_zero_handler=application_service.handle_message, tenant_zero_db=db,
            tenant_dir=platform.tenant_dir, clock=clock,
            pairing=lock_pairing)
        bot.gateway.notify_owner = _about_a_wearer
        bot.gateway.discord_app_id = shared.discord_app_id
        bot.invitations = InvitationNotifier(registry=platform.registry, send=discord_adapter.send_message, clock=clock)
        # A wearer's gateway commands over Chaster (halt, resume, leave, timezone, lock, ...; owner 2026-11-28) never depend on the inbox
        # watch below (2026-12-05: `halt` must always work).
        shared.chaster_pre["fn"] = lambda tenant_id, text, _gw=bot.gateway: asyncio.run_coroutine_threadsafe(
            _gw.chaster_command(tenant_id, text), bot.loop).result(timeout=120)
        # Owner, 2026-11-28 ("You approve first"): a stranger's message to the keyholder account comes to him with Approve / Ignore; an
        # invited wearer answers `accept` in Chaster; a wearer's own chat is never forwarded to him.
        if keyholder_inbox_coro is not None and chat_ready:
            from messaging.join_requests import JoinRequests
            from system.dm_actions import discord_user_resolver as _join_resolver
            from system.tenant_gateway import invitation_text as _invitation

            def _tenant_status(account: str, _reg=platform.registry):
                tenant = _reg.find_by_chaster_account(account)
                return None if tenant is None or tenant.status.value == "removed" else tenant.status.value

            def _on_invited(account: str, conversation_id: str, text: str, _gw=bot.gateway, _a=chaster_adapter):
                future = asyncio.run_coroutine_threadsafe(_gw.chaster_invited(account, text), bot.loop)
                reply = future.result(timeout=120)
                if reply and not _a.send_now(conversation_id, reply):
                    logger.warning("The answer to an invited person could not be sent over Chaster.")

            inbox.tenant_status = _tenant_status
            def _invited_since(account: str, _reg=platform.registry):
                tenant = _reg.find_by_chaster_account(account)
                return tenant.invited_at if tenant is not None else None

            inbox.on_invited = _on_invited
            inbox.invited_since = _invited_since
            inbox.join = JoinRequests(
                core, owner_user_id=config.owner_user_id, resolve_user=_join_resolver(core),
                invite=lambda account, name, now, _reg=platform.registry: _reg.invite_chaster(
                    display_name=name, chaster_account_id=account, invited_by=f"owner:{config.owner_user_id}", now=now),
                send=chaster_adapter.send_now, invitation=_invitation, now=clock.now)
            bot.dm_actions["joinreq"] = inbox.join
            # D287 (owner, 2026-12-23): their public statistics with every request, and his saved message to a good fit. Only Approve invites.
            from chaster.profile_client import ChasterProfileClient as _Profiles
            from messaging.applicants import Applicants, saved_message

            def _only_theirs(conversation_id: str, account: str, now, _t=chat_tokens, _c=chat_client):
                found = _t.call_with_token(kh_user, now=now, operation=lambda token: _c.list_messages(access_token=token, conversation_id=conversation_id))
                return bool(found) and all(m.get("user") == account for m in found)

            inbox.applicants = Applicants(
                profile=lambda name, now, _p=_Profiles(): chat_tokens.call_with_token(
                    kh_user, now=now, operation=lambda token: _p.get_public_profile(access_token=token, username=name)),
                places_taken=lambda _reg=platform.registry: sum(not t.is_tenant_zero for t in _reg.list_tenants()),
                known=lambda account, _reg=platform.registry: any(t.chaster_account_id == account for t in _reg.list_tenants(include_removed=True)),
                message=lambda _f=Path(config.db_path).parent / "tester_message.txt": saved_message(_f), only_theirs=_only_theirs, send=chaster_adapter.send_whole)
    def research_exporters():
        found = [wiring.research_exporter] if wiring.research_exporter is not None else []
        if bot.tenant_supervisor is not None:
            found += [r.wiring.research_exporter for r in list(bot.tenant_supervisor.runtimes.values()) if r.wiring.research_exporter is not None]
        return found

    bot.research_export = research_export_loop_for(config, research_exporters, clock)
    if bot.research_export is not None:
        logger.info("Research telemetry link configured (records only with ENABLE_RESEARCH_TELEMETRY and each wearer's `research on`).")
    # The detectors and the one question-and-judge path every finding takes (owner, 2026-11-10: there is no second person to press a keyholder button).
    def judge_complete(system_prompt: str, user_message: str) -> str:
        # The language model only judges whether the wearer's own explanation accounts for a finding (infractions/judge.py). Health and safety are decided in code first.
        return ollama_model.generate(request=ModelGenerationRequest(
            messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=system_prompt),
                      ModelMessage(role=ModelMessageRole.USER, content=user_message)),
            max_output_characters=600, deterministic=True,
        ))

    from system.keyholder_lock_source import get_lock_stayed_locked
    from system.single_account import bot_extension_writes, bot_keyholder_work, bot_lock_actions
    detectors = build_detectors(config, core, token_manager=background_tokens or chaster_token_manager, lock_client=chaster_lock_client,
                                connections=chaster_connections, vacation=wiring.vacation, complete=judge_complete,
                                stayed_locked=lambda a, b, c=core: get_lock_stayed_locked(c, a, b),
                                lock_of=_owner_lock_id(config, getattr(wiring, "owner_lock", None)),
                                bot_actions=bot_lock_actions(core),
                                first_seen=getattr(getattr(wiring, "release_task", None), "engine", None) and wiring.release_task.engine.get_first_seen_at,
                                bot_extension_writes=bot_extension_writes(core), bot_keyholder_work=bot_keyholder_work(core))
    if exemption_dm is not None:
        # Owner, 2026-11-13: the wearer got the keyholder's button and approved their own exemption. The system decides now, on their reason.
        from exemptions.judge import ExemptionJudge
        exemption_dm.service.set_judge(ExemptionJudge(judge_complete))
        exemption_service = exemption_dm.service
        exemption_service.hygiene_trust_domain = config.hygiene_trust_domain or "hygiene"
        from zoneinfo import ZoneInfo
        exemption_service.local_zone = ZoneInfo(config.app_timezone)     # D108: school/work exemptions end the same evening
        from schedule_settings.service import week_days_for            # D110 (owner 2026-12-05: PE Wed and Fri); D151: `schedule pe`
        exemption_service.school_days = week_days_for(config.db_path, "pe")
        from schedule_settings.service import days_off_for
        exemption_service.days_off = days_off_for(config.db_path)      # D281

        def exemption_reason(user_id, text, now, service=exemption_service):
            return service.give_reason(user_id, text, now) if service.awaiting_reason(user_id) else None

        application_service.exemption_reason = exemption_reason
        if detectors.signals is not None:
            def record_override(tx, row, now, signals=detectors.signals):
                domain = (config.hygiene_trust_domain or "hygiene") if row.get("kind") == "hygiene" else (config.check_in_trust_domain or "routine")
                return signals.record_override_in_transaction(tx, user_id=row["user_id"], subject_id=row["id"], trust_domain=domain, now=now,
                                                              facts=f"Declined {row.get('kind') or 'exemption'} ({row.get('category') or 'extra hygiene'}) taken anyway at {now.isoformat()}.")

            exemption_service.set_override_signal(record_override)
        logger.info("Exemption requests are decided by the system on the wearer's reason (health and safety in code first).")
    for note in detectors.notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if detectors.signals is not None:
        bot.dm_actions["infraction"] = InfractionDm(detectors.signals, resolve_user=resolve_user, now=clock.now)
        application_service.explanations = detectors.signals
        detectors.signals.local = lambda at, cfg=window_config_from(config): cfg.local(at)
        from system.self_report_wiring import just_released_reader, make_self_reports, offer_tonight_once
        _exemptions = getattr(bot, "exemptions", None)
        _owner_lock = getattr(wiring, "owner_lock", None)

        from system.self_report_wiring import opening_allows_coming

        def _released_now(now, ex=_exemptions, lock=_owner_lock, user=config.owner_user_id):
            # Owner, 2026-11-29: coming is fine while he is open (a hygiene or partner opening) or without a lock (a release). D196 (owner,
            # 2026-12-13): not while the cage is off for an exemption.
            return (ex is not None and opening_allows_coming(ex.in_force_kind(user))) or (lock is not None and lock.known_unlocked(now))

        def _exemption_open(now, ex=_exemptions, user=config.owner_user_id):
            return ex is not None and ex.in_force_kind(user) == "exemption"

        _routine = config.check_in_trust_domain or "routine"
        offer_self_report, confession_check = make_self_reports(detectors.signals, hygiene_domain=config.hygiene_trust_domain or "hygiene",
                                                                routine_domain=_routine, released_now=_released_now, exemption_open=_exemption_open,
                                                                just_released=just_released_reader(core, config.owner_user_id))
        application_service.self_reports = offer_self_report
        application_service.todays_tasks = _todays_tasks          # live, 2026-11-30: "what is the task today?" from the records
        from system.self_report_wiring import exemption_until_reader
        application_service.exemption_until = exemption_until_reader(config, core)        # D219
        application_service.confession_check = confession_check
        # Owner, 2026-11-29 ("Apply the new rule to it"): his message of 22:41 that night gets the card once (his install only).
        try:
            from datetime import datetime as _dt, timezone as _tz
            if _his:
                offer_tonight_once(detectors.signals, core, user_id=config.owner_user_id, routine_domain=_routine,
                                   statement="I just made myself cum in the cage.", said_at=_dt(2026, 11, 29, 21, 41, 31, tzinfo=_tz.utc), now=clock.now())
        except Exception:
            logger.exception("The 29 Nov self-report card could not be offered.")
    if detectors.signals is not None:             # owner, 2026-11-30: the judge sees what the bot itself saw in that window
        from system.keyholder_lock_source import describe_records
        detectors.signals.records = lambda start, end, c=core: describe_records(c, start, end)
    if detectors.hygiene is not None:
        bot.dm_actions["hygiene"] = HygieneDm(detectors.hygiene, resolve_user=resolve_user, now=clock.now)
    if detectors.active:
        bot.detectors = detector_loop(detectors, clock)
    if detectors.signals is not None:
        lease = _last_alive        # live, 30 Nov: off 23:11-05:26, the appeal window ran out unseen and the incident counted at boot
        if lease is not None and lease["acquired_at"]:
            from infrastructure.time_format import parse_iso as _parse_iso
            moved = detectors.signals.extend_for_downtime(down_since=_parse_iso(lease["acquired_at"]), back_at=clock.now())
            from audit_log.service import record_downtime        # owner, 2026-11-30: each stretch the bot was off, in the audit log
            record_downtime(core, down_since=_parse_iso(lease["acquired_at"]), back_at=_booted_at, deadlines_moved=moved or 0, now=clock.now())
            if moved:
                logger.info("The bot was down for a while: %d open question deadline(s) moved by that time.", moved)
    # Phase I4: community review results. A rejection becomes the same question to the wearer (read-only towards Chaster, its own loop).
    from peer_review.wiring import build_peer_review_watch, peer_review_loop
    ask_wearer = None
    if detectors.signals is not None:
        from infractions.signals import SignalKind
        review_domain = config.peer_review_trust_domain or "routine"
        review_wearer = config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id

        def ask_wearer(incident_id, description, now):
            detectors.signals.raise_signal(user_id=review_wearer, kind=SignalKind.PHOTO_REJECTED, subject_id=incident_id, trust_domain=review_domain, now=now,
                                           detail="A verification photo was rejected by community review.",
                                           wearer_text="The community rejected your verification photo. What happened?",
                                           facts=description, window=(now, now), incident_id=incident_id)
    peer = build_peer_review_watch(config, core, token_manager=background_tokens or chaster_token_manager, lock_client=chaster_lock_client,
                                   connections=chaster_connections, ask_wearer=ask_wearer)
    for note in peer.notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if peer.watch is not None:
        from peer_review.discord_buttons import PeerReviewButtonHandler, decision_actions
        from peer_review.wiring import build_peer_review_decisions, queued_send
        bot.peer_review_buttons = PeerReviewButtonHandler(build_peer_review_decisions(config, core), owner_user_id=config.owner_user_id,
                                                          owner_discord_id=peer.owner_target, now=clock.now)
        bot.peer_reviews = peer_review_loop(peer.watch, clock, interval_seconds=peer.interval_seconds,
                                            send=queued_send(notification_queue, user_id=config.owner_user_id, clock=clock),
                                            owner_target=peer.owner_target, view_for=decision_actions, embed_for=lambda spec: spec,
                                            incident_notices=peer.incident_notices)
    # Proof spot checks (owner, 2026-11-13; honesty and proof, slice 3): a random share of timely Done reports is checked through a Chaster task.
    from system.proof_wiring import build_proof_checks, proof_loop
    proof_notes: list[str] = []
    # D290 (owner, 2026-12-23): a health break stops tasks, workouts, spot checks, chores and photo check-ins; the days still count.
    from health_break.service import HealthBreak, PausedOrResting
    health_break = HealthBreak(core, user_id=config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id)
    application_service.health_break = health_break
    proof_checks = build_proof_checks(config, core, coach_dm=coach_dm, signals=detectors.signals, keyholder_tokens=background_tokens or chaster_token_manager,
                                      lock_client=chaster_lock_client, owner_lock=wiring.owner_lock, vacation=PausedOrResting(wiring.vacation, core),
                                      window_cfg=window_config_from(config), clock=clock, notes=proof_notes)
    for note in proof_notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if proof_checks is not None:
        from system.dm_actions import ProofDm
        bot.dm_actions["proof"] = ProofDm(proof_checks, resolve_user=resolve_user, now=clock.now)
        bot.proof_checks_loop = proof_loop(proof_checks, clock)
        if peer.watch is not None:
            peer.watch.is_spot_check = lambda obs, checks=proof_checks: checks.is_check_task(obs.task_id)
    # Verified recovery tasks (owner, 2026-11-14; brat taming B3): a chore shown in Chaster earns 2 hours off a Penalty Window.
    from system.recovery_wiring import build_recovery_tasks, recovery_loop
    recovery_notes: list[str] = []
    recovery_tasks = build_recovery_tasks(core, proof_checks=proof_checks, window_cfg=window_config_from(config), notes=recovery_notes)
    for note in recovery_notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if recovery_tasks is not None:
        from system.dm_actions import RecoveryDm
        bot.dm_actions["recovery"] = RecoveryDm(recovery_tasks, resolve_user=resolve_user, now=clock.now)
        bot.recovery_tasks_loop = recovery_loop(recovery_tasks, clock, enabled=lambda u=recovery_tasks.user_id: features.is_on(u, "recovery_tasks"))
        if peer.watch is not None:
            peer.watch.is_spot_check = (lambda obs, checks=proof_checks, rec=recovery_tasks:
                                        checks.is_check_task(obs.task_id) or rec.is_recovery_task(obs.task_id))
    # Daily obedience tasks (owner, 2026-11-14; work queue Q4b): one erotic / BDSM or workout task a day in free time, shown in Chaster.
    from system.obedience_wiring import build_obedience
    obedience_notes: list[str] = []
    obedience = build_obedience(config, core, proof_checks=proof_checks, signals=detectors.signals, window_cfg=window_config_from(config), exemptions=bot.exemptions,
                                notes=obedience_notes, features=features)
    for note in obedience_notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if obedience is not None:
        # Owner, 2026-11-29: "the system shouldn't clash with social and especially romantic life": "I have plans" (system/plans_wiring.py).
        from system.plans_wiring import wire_plans
        wire_plans(obedience, core, application_service, getattr(wiring, "daily", None))
        # D285 (owner, 2026-12-23): misses the bot caused, replies that deny the records. The PC being off is his own switch, so it is no reason here.
        from lines.service import get_lines_owed as _lines_owed
        from system.fact_check import FactCheck
        from system.own_fault import wire_own_fault
        fault = wire_own_fault(core, user_id=obedience.user_id, local=window_config_from(config).local, off_counts=False,
                       check_ins=wiring.check_ins if getattr(wiring.check_ins, "user_id", None) == obedience.user_id else None, obedience=obedience,
                       signals=detectors.signals)
        facts = FactCheck(core, user_id=obedience.user_id, local=window_config_from(config).local, tasks=_todays_tasks, lines=lambda user: _lines_owed(core, user))
        application_service.fact_check = facts.check
        bot.corrections_loop = _every(facts.correct_sent, clock, seconds=120.0)
        from system.self_check import ErrorTally, SelfCheck                # D286: once a day, what it can put right itself, and what only he can decide
        tally = ErrorTally()
        logging.getLogger().addHandler(tally)
        bot.self_check_loop = _every(SelfCheck(
            core, user_id=obedience.user_id, local=window_config_from(config).local, own_fault=fault, obedience=obedience, errors=tally,
            tell_owner=lambda key, text: notification_queue.enqueue(user_id=obedience.user_id, kind="settings", dedupe_key=key, text=text, now=clock.now())).tick,
            clock, seconds=600.0)
        # Owner, 2026-11-29 ("Yes, undo it"): he told the bot about his date at 09:44 on 28 Nov, before the task's deadline. Once: the task
        # becomes "I have plans", the incident is withdrawn (its Trust weight, warning and lines go), and the day becomes a paused day.
        try:
            from system.plans_wiring import correct_28_nov
            if _his:                              # his install only (system/his_install.py)
                correct_28_nov(obedience, TrustManager(config.db_path, core=core), getattr(wiring, "daily", None), now=clock.now())
        except Exception:
            logger.exception("The 28 Nov date correction could not be made.")
    if obedience is not None:
        from system.dm_actions import ObedienceDm
        # Owner, 2026-11-17: the bot runs his Deep Diver through Intiface Central on this PC, only after "It's in: run it" on a task.
        from toy_control.session import ToySessions
        from toy_control.store import ToyLevels
        from toy_control.client import DEFAULT_URL
        from toy_control.launcher import IntifaceLauncher
        obedience.toy = ToySessions(start_intiface=IntifaceLauncher(DEFAULT_URL))   # owner, 2026-11-25: Intiface started on its own
        obedience.toy_levels = ToyLevels(core, user_id=obedience.user_id)
        from obedience.service import OWNER_ADDED_GEAR
        obedience.default_owned = obedience.default_owned | OWNER_ADDED_GEAR   # his gear bought since 2026-11-14 (owner, 2026-11-25/28)
        bot.dm_actions["obedience"] = ObedienceDm(obedience, resolve_user=resolve_user, now=clock.now)
        bot.obedience_loop = obedience.loop(clock)
        application_service.gear_command = obedience.gear_command
        from system.gear_talk import GearTalk, gear_meaning               # D165 (owner, 2026-12-10): gear he mentions is asked about, no command needed
        gear_talk = GearTalk(user_id=obedience.user_id, obedience=obedience, meaning=gear_meaning(ollama_model))
        # D178 (owner, 2026-12-11): what other wearers can say in ordinary words works for him too.
        from system.owner_everyday import wire_owner
        from system.seal_check import READ_PROMPT as _SEAL_PROMPT, READ_SCHEMA as _SEAL_SCHEMA, SealCheck
        from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL as _SEAL_MODEL, ollama_reader as _seal_reader
        from system.wearer_intent import intent_reader
        owner_day = wire_owner(application_service, obedience, features=features, gear=gear_talk, exemptions=getattr(bot, "exemptions", None), signals=detectors.signals,
                               seal=SealCheck(core, user_id=obedience.user_id, tell_keyholder=lambda key, text: logger.info("Seal check (%s): %s", key, text),
                                              read=_seal_reader(config.ollama_host, _SEAL_MODEL, prompt=_SEAL_PROMPT, schema=_SEAL_SCHEMA)),
                               meaning=intent_reader(ollama_model), local=window_config_from(config).local)
        bot.dm_actions["wearer"] = ObedienceDm(owner_day, resolve_user=resolve_user, now=clock.now)
        from messaging.typed_actions import TypedActions as _Typed
        owner_day.forget_options = lambda card, typed=_Typed(core), u=obedience.user_id: typed.withdraw(u, card)      # D198
        application_service.extra_task_command = obedience.extra_task_command     # `extra task` (owner, 2026-11-16)
        application_service.toy_command = obedience.toy_command                   # `run toy [minutes]` (owner, 2026-11-23)
        from system.obedience_wiring import build_task_board               # P1 (owner, 2026-11-15): the weekly task board
        task_board = build_task_board(core, obedience, window_config_from(config),
                                      enabled=lambda u=obedience.user_id: features.is_on(u, "task_board"))
        bot.dm_actions["board"] = ObedienceDm(task_board, resolve_user=resolve_user, now=clock.now)
        bot.task_board_loop = task_board.loop(clock)
        try:
            task_board.raise_old_rewards(clock.now())       # owner, 2026-11-30: this week's board gets the new rewards once
        except Exception:
            logger.exception("The board rewards could not be raised.")
        # Owner, 2026-11-28: Saturday's task went out as "Leg day A" (a skipped B had counted as done); he does B, lighter, as the plan says.
        # Recorded as B once, so the next Saturday is A.
        if obedience is not None and getattr(obedience, "training", None) is not None:
            try:
                from datetime import date as _d2
                obedience.training.correct_session(_d2(2026, 11, 28), "legs_b", reason="the task went out as A; he did B (owner)", now=clock.now())
            except Exception:
                logger.exception("The 28 Nov leg day could not be recorded as B.")
        training_plan = getattr(obedience, "training", None)
        if training_plan is not None:
            from system.dm_actions import TrainingDm
            bot.dm_actions["training"] = TrainingDm(training_plan, resolve_user=resolve_user, now=clock.now)
            application_service.training_log = training_plan.log
            application_service.training_extra = training_plan.extra
            desk = getattr(getattr(bot, "coach_dm", None), "_desk", None)
            if desk is not None:
                desk.training_day = training_plan.is_training_day
        if peer.watch is not None:
            before_obedience = peer.watch.is_spot_check
            peer.watch.is_spot_check = lambda obs, before=before_obedience, ob=obedience: before(obs) or ob.is_obedience_task(obs.task_id)
    # G3 (owner, 2026-11-15): while locked, switching off photo check-ins, conditioning or the weekly review waits 24 hours and is asked about.
    from features.service import FEATURES as _FEATURES
    from opt_outs.service import SWITCHES, OptOuts
    from system.coach_dm import goal_targets_frozen
    from system.dm_actions import OptOutDm
    opt_cfg = window_config_from(config)
    opt_outs = OptOuts(core, locked=goal_targets_frozen(wiring.iron_contract),
                       local_clock=lambda t, cfg=opt_cfg: cfg.local(t).strftime("%a %d %b %H:%M"))
    for key in SWITCHES:
        opt_outs.register(key, lambda user, now, k=key: application_service.apply_off(k, user, now))
    application_service.opt_outs = opt_outs
    opt_outs.register_features(features.apply_off, label=lambda key: _FEATURES[key][0] if key in _FEATURES else None)
    # Owner, 2026-11-25: a schedule change that frees time waits 24 hours while locked, like a switch-off.
    opt_outs.register_schedule(schedule.apply_change, label=schedule.describe)
    schedule.request_change = opt_outs.request_off
    features.request_off = opt_outs.request_off
    features.withdraw = opt_outs.withdraw
    if obedience is not None:              # owner, 2026-11-16: "gear remove shouldn't work instantly"
        from obedience.service import GEAR as _GEAR
        opt_outs.register_gear(lambda user, piece, now, ob=obedience: ob.set_gear(piece, 0, now, reason="asked_after_24h"),
                               label=lambda piece: _GEAR.get(piece, piece))
        obedience.remove_wait = lambda user, piece, now, o=opt_outs: o.request_off(user, f"gear:{piece}", now)
        obedience.add_hook = lambda user, piece, now, o=opt_outs: o.withdraw(user, f"gear:{piece}", now)
    bot.dm_actions["optout"] = OptOutDm(opt_outs, resolve_user=resolve_user, now=clock.now)
    bot.opt_outs_loop = opt_outs.loop(clock)
    # The tamper watch (owner, 2026-11-16): a commit not by Claude, a dirty start or stored history edited while the bot was off is asked about.
    tamper_user = wiring.check_ins.user_id if wiring.check_ins is not None else config.owner_user_id
    if detectors.signals is not None and tamper_user:
        from infractions.signals import SignalKind as _TamperKind
        from tamper_watch.service import TamperWatch
        _honesty = getattr(config, "honesty_trust_domain", None) or "honesty"
        from infrastructure.time_format import parse_iso as _tw_parse
        tamper = TamperWatch(core, repo=Path(__file__).resolve().parents[1], trusted_ref=getattr(config, "tamper_trusted_ref", None),
                             last_alive=_tw_parse(_last_alive["acquired_at"]) if _last_alive is not None and _last_alive["acquired_at"] else None,
                             booted_at=_booted_at,
                             raise_finding=lambda f, now, s=detectors.signals: s.raise_signal(
                                 user_id=tamper_user, kind=_TamperKind.TAMPERING, subject_id=f.subject_id, trust_domain=_honesty, now=now,
                                 detail=f.detail, wearer_text=f.wearer_text, facts=f.facts))
        bot.tamper_watch_loop = tamper.loop(clock)
        logger.info("Tamper watch enabled: code changes not by Claude, a dirty start and edited history are asked about.")
    # G4 (owner, 2026-11-15): changed time settings (after a restart) and the runtime halt are asked about and listed in the weekly review.
    from infrastructure.time_format import iso as iso_time
    from system.composition import runtime_halted
    from settings_watch.service import SettingsWatch, config_values
    settings_user = getattr(proof_checks, "user_id", None) or getattr(config, "check_in_user_id", None)
    settings_watch = None
    if settings_user:
        halted = runtime_halted(core)
        settings_watch = SettingsWatch(core, user_id=settings_user,
                                       values=lambda: {**config_values(config), "halt": "on" if halted() else "off"})
        bot.settings_watch_loop = settings_watch.loop(clock)
    # G2 (owner, 2026-11-15): health uses counted; from the 3rd in 7 days the keyholder asks once a week; never restricts anything.
    from system.health_pattern import HealthPattern, health_uses, week_label
    health_user = getattr(proof_checks, "user_id", None) or getattr(config, "check_in_user_id", None)
    health_cfg = window_config_from(config)
    if health_user:
        health_pattern = HealthPattern(core, user_id=health_user, iso_week=week_label(health_cfg.local),
                                       paused=lambda now, u=health_user: wiring.vacation.is_paused(u, now))
        bot.health_pattern_loop = health_pattern.loop(clock)
        logger.info("Health uses are counted (G2): from the 3rd in 7 days the keyholder asks once a week; nothing is restricted.")
    # Weekly review (owner, 2026-11-13; roadmap slice 5): Sunday 19:00 local, the week in plain facts, written by code.
    from system.weekly_review_wiring import build_weekly_review
    weekly_notes: list[str] = []
    weekly_review = build_weekly_review(core, coach_dm=coach_dm, proof_checks=proof_checks, vacation=wiring.vacation,
                                        window_cfg=window_config_from(config), notes=weekly_notes)
    for note in weekly_notes:
        (logger.warning if "NOT active" in note else logger.info)(note)
    if weekly_review is not None:
        application_service.weekly_review = weekly_review
        bot.weekly_review_loop = weekly_review.loop(clock)
        if recovery_tasks is not None:
            weekly_review.recovery_between = recovery_tasks.get_tasks_between      # work queue Q4
        if settings_watch is not None:
            weekly_review.settings_between = (lambda start, end, cfg=health_cfg, sw=settings_watch:
                                              sw.get_changes_between(iso_time(cfg.to_utc(start, dt_time(0, 0))), iso_time(cfg.to_utc(end, dt_time(0, 0)))))
        if obedience is not None:
            from system.plans_wiring import wire_weekly
            wire_weekly(weekly_review, core, obedience.user_id)      # owner, 2026-11-29: each "I have plans" shows in the review
        if health_user:
            weekly_review.health_between = (lambda start, end, u=health_user, cfg=health_cfg:
                                            health_uses(core, u, cfg.to_utc(start, dt_time(0, 0)), cfg.to_utc(end, dt_time(0, 0))))
    # Photo check-ins (owner, 2026-11-13): the submission times of the verification pictures on the connected account's locked locks.
    photo_account = config.chaster_execution_keyholder_user_id
    photo_tokens = background_tokens or chaster_token_manager
    if wiring.check_ins is not None and photo_account and photo_tokens is not None and chaster_connections is not None:
        from chaster.lock_directory import LockDirectory, own_locked_ids
        from chaster.peer_reviews import PeerReviewReader
        from supervision.photo_check_ins import PhotoCheckInSwitch
        photo_owner = getattr(config, "owner_chaster_account_id", None)
        photo_directory = LockDirectory(token_manager=photo_tokens, lock_client=chaster_lock_client, connections=chaster_connections)
        photo_reader = PeerReviewReader(token_manager=photo_tokens, lock_client=chaster_lock_client)

        def photo_times(now, directory=photo_directory, reader=photo_reader, account=photo_account, owner=photo_owner):
            ids = own_locked_ids(directory.list_account_locks(user_id=account, now=now), owner)      # never another wearer's picture (D156)
            return reader.picture_times(user_id=account, lock_ids=ids, now=now) if ids else None

        wiring.check_ins.photo_times = photo_times
        _rt = getattr(wiring, "release_task", None)
        if _rt is not None:                  # A5 (owner, 2026-11-16): more photo check-ins on a long lock
            wiring.check_ins.lock_days = (lambda now, rt=_rt: (lambda first: None if first is None else (now - first).total_seconds() / 86400)(
                rt.engine.get_lock_first_seen()))
        application_service.photo_check_ins = PhotoCheckInSwitch(consent=wiring.check_ins.photo_consent, user_id=wiring.check_ins.user_id)
        logger.info("Photo check-ins available (%s).", "on" if wiring.check_ins.photo_consent.is_on(wiring.check_ins.user_id)
                    else "off until the wearer sends `photo check-ins on`")
    if wiring.check_ins is not None:
        # The morning report (owner, 2026-11-15; roadmap item 5): asked on his first message of the day, due by 12:00 / 13:00 (or 2 h after
        # the bot came back that morning); none = a missed check-in. Suspended during a wear exemption or the runtime halt (a vacation pauses all).
        from system.composition import runtime_halted as _morning_halted
        wiring.check_ins.morning_on = True
        wiring.check_ins.photo_instead = True              # D298
        health_break.report_asked = lambda c=wiring.check_ins: not c.photos_on()
        wiring.check_ins.online_since = clock.now()
        wiring.check_ins.morning_suspended = (lambda now, ex=bot.exemptions, u=wiring.check_ins.user_id, halted=_morning_halted(core):
                                              (ex is not None and ex.wear_exemption_in_force(u)) or halted())
        wiring.check_ins.photo_suspended = (lambda now, ex=bot.exemptions, u=wiring.check_ins.user_id:
                                            ex is not None and ex.wear_exemption_in_force(u))
        wiring.check_ins.resting, wiring.check_ins.morning_extra = health_break.is_on, health_break.morning_question             # D290
        # The protocol ladder, no debate, the wellbeing check (owner, 2026-11-16; autonomous queue A2-A4).
        from obedience.service import get_obedience_today
        from system.protocol_wiring import build_protocol, protocol_loop
        _cfg = window_config_from(config)
        wiring.check_ins.morning_enabled = lambda u=wiring.check_ins.user_id: features.is_on(u, "morning_report")
        from health_break.service import get_last_health_break_end
        ladder = build_protocol(core, user_id=wiring.check_ins.user_id, check_ins=wiring.check_ins, window_cfg=_cfg,
                                obedience=obedience, workouts=lambda u=wiring.check_ins.user_id: features.is_on(u, "workouts"),
                                held_from=lambda now, u=wiring.check_ins.user_id: get_last_health_break_end(core, u),
                                enabled=lambda u=wiring.check_ins.user_id: features.is_on(u, "protocol"),
                                paused=lambda now, u=wiring.check_ins.user_id: (wiring.check_ins.morning_suspended(now) or wiring.vacation.is_paused(u, now)
                                                                                        or health_break.is_on(now)),
                                todays_task_open=lambda now, u=wiring.check_ins.user_id: any(
                                    t["state"] == "in Chaster, photo not sent yet" for t in get_obedience_today(core, u, _cfg.local(now).date().isoformat())))
        application_service.protocol_gate = ladder.gate
        from system.dm_actions import ObedienceDm as _ProgramDm
        bot.dm_actions["protocol"] = _ProgramDm(ladder, resolve_user=resolve_user, now=clock.now)
        bot.program = ladder
        if bot.exemptions is not None:
            bot.exemptions.relock_words = ladder.relock_words
        bot.protocol_loop = protocol_loop(ladder, clock)
        # Temptations that cost (owner, 2026-11-16; P5, queue B7).
        from system.protocol_wiring import window_left_hours_for
        from system.temptation_wiring import build_temptations
        _window_left = window_left_hours_for(core)
        temptations = build_temptations(core, user_id=wiring.check_ins.user_id, window_cfg=_cfg,
                                        # Leak audit 2026-11-16: a temptation needs the Deep Diver on the gear list (it was offered after `gear remove`).
                                        blocked=lambda now, u=wiring.check_ins.user_id: (not features.is_on(u, "temptations")
                                                                                         or (obedience is not None and "deep_diver" not in obedience.owned_gear())
                                                                                         or wiring.check_ins.morning_suspended(now)
                                                                                         or wiring.vacation.is_paused(u, now) or health_break.is_on(now) or _window_left(now) is not None))
        temptations.waits = ladder.training_first
        from system.dm_actions import ObedienceDm as _TemptationDm
        bot.dm_actions["temptation"] = _TemptationDm(temptations, resolve_user=resolve_user, now=clock.now)
        # Owner, 2026-11-28 ("controlled by the system in every single task having it"): the bot runs the Deep Diver for an accepted temptation.
        if obedience is not None and getattr(obedience, "toy", None) is not None:
            temptations.toy = obedience.toy
            temptations.toy_level = getattr(obedience, "toy_levels", None) and obedience.toy_levels.level
            temptations.notify = (lambda key, text, actions, u=wiring.check_ins.user_id:
                                  notification_queue.enqueue(user_id=u, kind="temptation", dedupe_key=key, text=text, now=clock.now(), actions=actions,
                                                             immediate=True))
        # Owner, 2026-11-28: edging during a release session earns +0.05 (the bot runs the toy). His own bot only.
        if getattr(temptations, "toy", None) is not None and getattr(wiring, "release_engine", None) is not None:
            _engine = wiring.release_engine
            temptations.last_release = lambda u=wiring.check_ins.user_id, e=_engine: e.last_confirmed_release(u)
            temptations.release_session_over = _engine.release_session_over
            temptations.resting = health_break.is_on
            temptations.clock_now = clock.now
        bot.temptations_loop = temptations.loop(clock)
    if exemption_dm is not None and detectors.signals is not None:
        domain = config.hygiene_trust_domain or "hygiene"
        if TrustManager(config.db_path, core=core).get_domain_state(domain) is not None:
            exemption_dm.service.set_overrun_signal(overrun_signal(detectors.signals, trust_domain=domain))
        # G5 (owner, 2026-11-15): a health opening or health exemption is reviewed afterwards when a stored fact puts it in doubt.
        honesty = getattr(config, "honesty_trust_domain", None) or "honesty"
        if TrustManager(config.db_path, core=core).get_domain_state(honesty) is not None:
            from zoneinfo import ZoneInfo
            from infractions.health_claims import claim_review_signal
            exemption_dm.service.raise_claim = claim_review_signal(detectors.signals, trust_domain=honesty, local_zone=ZoneInfo(config.app_timezone))
    # The bot keeps the owner's required lock settings true on Chaster by itself, never past a halt.
    extension_guard = build_extension_guard(config, core, notifications=notification_queue, token_manager=essential_tokens or chaster_token_manager, lock_client=chaster_lock_client,
                                            connections=chaster_connections, halt_source=platform.halt if platform is not None else None, clock=clock,
                                            owner_lock_id=_owner_lock_id(config, wiring.owner_lock),
                                            hygiene_score=_hygiene_score(config, core))
    if extension_guard is not None:
        bot.extension_guard = extension_guard_loop(extension_guard, clock, interval_seconds=config.extension_guard_poll_seconds)
    # Owner, 2026-11-15: after a planned hygiene opening the relock picture is due within 30 minutes (while it is required).
    relock_account = config.chaster_execution_keyholder_user_id
    relock_tokens = background_tokens or chaster_token_manager
    relock_lock = _owner_lock_id(config, getattr(wiring, "owner_lock", None))
    relock_pictures_fn = None                    # the release window (B3) reads the same pictures
    if bot.exemptions is not None and detectors.signals is not None and relock_account and relock_tokens is not None and relock_lock is not None:
        from chaster.hygiene_policy import HYGIENE_PICTURE_BELOW
        from chaster.peer_reviews import PeerReviewReader
        from infractions.signals import SignalKind
        relock_reader = PeerReviewReader(token_manager=relock_tokens, lock_client=chaster_lock_client)
        relock_score = _hygiene_score(config, core)

        def relock_pictures(start, end, reader=relock_reader, lock_of=relock_lock, account=relock_account):
            lock = lock_of(clock.now())
            if not lock:
                return None
            times = reader.picture_times(user_id=account, lock_ids=[lock], now=clock.now())
            return None if times is None else any(start <= t <= end for t in times)

        def raise_missing_picture(row, now, signals=detectors.signals, domain=config.hygiene_trust_domain or "hygiene"):
            from infrastructure.time_format import parse_iso as _parse
            relocked = _parse(row["relocked_at"])
            signals.raise_signal(user_id=row["user_id"], kind=SignalKind.RELOCK_PICTURE_MISSING, subject_id=row["id"], trust_domain=domain, now=now,
                                 detail="No verification picture within 30 minutes of relocking after a planned hygiene opening.",
                                 wearer_text="No relock picture arrived in Chaster within 30 minutes of closing your hygiene opening. What happened?",
                                 facts=f"Planned hygiene opening relocked at {row['relocked_at']}; no verification picture by 30 minutes later.",
                                 window=(relocked, now))

        bot.exemptions.relock_pictures = relock_pictures
        relock_pictures_fn = relock_pictures
        bot.exemptions.picture_required = lambda _at, score=relock_score: (lambda s: s is not None and s < HYGIENE_PICTURE_BELOW)(score())
        bot.exemptions.raise_missing_picture = raise_missing_picture
        logger.info("Relock picture check active: due within 30 minutes of a planned hygiene relock while hygiene Trust is below 0.70.")
        logger.info("Extension guard enabled: every %d s, subject to the runtime halt.", config.extension_guard_poll_seconds)
    bot.keyholder_inbox = keyholder_inbox_coro
    # Owner, 2026-11-13: once a day, a read-only comparison with GitHub; a newer version is announced to the owner, never installed.
    if getattr(config, "enable_update_check", True) and config.owner_user_id:
        from system.update_check import update_check_loop
        bot.update_check = update_check_loop(Path(__file__).resolve().parents[1], lambda key, text: notification_queue.enqueue(
            user_id=config.owner_user_id, kind="update_check", dedupe_key=key, text=text, now=clock.now()))
        logger.info("Update check enabled: once a day, the owner is told about a newer version on GitHub (nothing is installed).")
    # One outbound queue for every proactive notice: retries, quiet hours and the channel preference live here.
    notice_user = config.check_in_user_id or config.chaster_execution_wearer_user_id or config.owner_user_id
    bot.penalty_notices = penalty_notice_handlers(notice_user) if notice_user else None
    # Brat taming B2 (owner, 2026-11-14): lines for every confirmed incident, typed in the DM and counted by code; they hold planned hygiene and releases.
    if notice_user:
        from lines.service import LineService
        line_service = LineService(core, user_id=notice_user)
        from features.service import get_feature_on_in_transaction
        line_service.enabled = lambda tx, u=notice_user: get_feature_on_in_transaction(tx, u, "lines")
        from system.supervision_notice import supervision_notice_consumers
        # Owner, 2026-12-06: a DM when Supervision Mode starts and when it ends.
        bot.extra_consumers = {"lines": line_service.consumers(),
                               "supervision_notice": supervision_notice_consumers(notice_user, config.check_in_trust_domain)}
        application_service.lines = line_service
        if notice_user == config.owner_user_id:
            # D249 (owner, 2026-12-20, policy 2: "seeing directly how my decisions effect things"): each choice and what it led to, in one line.
            from effects.service import EffectsRecord
            from lines.service import get_lines_owed
            effects_record = EffectsRecord(core, user_id=notice_user, owed_lines=lambda: (get_lines_owed(core, notice_user) or {}).get("owed"))
            bot.extra_consumers["effects"] = effects_record.consumers()
            bot.effects_loop = effects_record.loop(now=clock.now)
            logger.info("Effect lines are active (one line per cause: what a choice led to).")
            # D250 (owner, 2026-12-20, idea 15): one summary at 21:00; routine notices without a deadline or button wait for it.
            try:
                from effects.service import get_effects_between
                from evening_summary.service import EveningSummary, fold_until
                from exemptions.service import get_opening_for_context
                from notifications.queue import set_deferral
                from obedience.service import get_obedience_today
                from training.service import get_planned_sessions
                _ez = ZoneInfo(config.app_timezone)
                _hhmm = lambda dt, z=_ez: dt.astimezone(z).strftime("%H:%M")
                summary = EveningSummary(
                    core, user_id=notice_user, zone=_ez, clock_text=_hhmm,
                    effects=lambda a, b: get_effects_between(core, notice_user, a, b),
                    lines_owed=lambda: get_lines_owed(core, notice_user),
                    today_tasks=lambda d: get_obedience_today(core, notice_user, d, clock=_hhmm),
                    opening=lambda now: get_opening_for_context(core, notice_user, now, _hhmm),
                    planned=lambda d: None if health_break.is_on(clock.now()) else get_planned_sessions(core, notice_user, d, d).get(d))
                summary.token_waits_for = lambda now, w=wiring: w.daily.get_token_waits_for(now) if getattr(w, "daily", None) is not None else None   # D273
                set_deferral(fold_until(_ez, user_id=notice_user))
                bot.evening_summary_loop = summary.loop(now=clock.now)
                bot.evening_summary = summary
                logger.info("The evening summary is active (21:00; routine notices without a deadline wait for it).")
            except Exception:
                logger.exception("The evening summary could not be set up; NOT active.")
        if notice_user == config.owner_user_id:
            line_service.resting = health_break.is_on          # D290
            line_service.grow_on = True          # D221 (Claude, 2026-12-17 mandate): his owed lines grow on a day with none written
            # D238 (owner, 2026-12-18): "Plug instead" runs his Deep Diver through the obedience module's one toy session slot.
            if obedience is not None and getattr(obedience, "toy", None) is not None:
                from zoneinfo import ZoneInfo
                line_service.toy = obedience.toy
                if getattr(obedience, "toy_levels", None) is not None:
                    line_service.toy_level = obedience.toy_levels.level
                line_service.zone = ZoneInfo(config.app_timezone)
                line_service.clock = clock.now
            # D253 (owner, 2026-12-20, idea 1 as a trial he can switch off): the keyholder chooses the punishment for a Warning.
            punish = None
            if obedience is not None:
                try:
                    from features.service import get_feature_on_in_transaction as _fon
                    from punishments.service import FEATURE as _PUNISH, Punishments
                    punish = Punishments(core, user_id=notice_user, today=obedience._ports.today,
                                         on_in_transaction=lambda tx: _fon(tx, notice_user, _PUNISH), plan_task=obedience.plan_punishment_task)
                    line_service.punish = punish
                    bot.punishments_loop = punish.loop(now=clock.now)
                    logger.info("Chosen punishments are active (trial; `chosen punishments off` switches them off).")
                except Exception:
                    logger.exception("Chosen punishments could not be set up; NOT active.")
                    punish = None
            # D254 (owner, 2026-12-20, idea 12 in his design): the strictness ratchet; each step is applied by its own module.
            try:
                from datetime import date as _date
                from obedience.service import get_training_outcomes as _outcomes
                from ratchet.service import Ratchet, get_ratchet_level, get_ratchet_level_in_transaction, get_ratchet_status
                from system.daily_evaluation import get_daily_evaluations
                from training.service import get_makeups
                from trust_manager.repository import TrustManager as _TM
                _rz, _tm = ZoneInfo(config.app_timezone), _TM(config.db_path, core=core)
                _level = lambda: get_ratchet_level(core, notice_user)
                ratchet = Ratchet(
                    core, user_id=notice_user, zone=_rz, first_week=_date(2026, 12, 21),        # "the Monday after it's built", an add week first
                    incidents=lambda a, b: [c.rule_group_id for c in _tm.get_confirmed_incidents_since(a) if c.created_at < b],
                    outcomes=lambda lo, hi: _outcomes(core, notice_user, lo, hi),
                    makeups=lambda lo, hi: get_makeups(core, notice_user, lo, hi),
                    paused_days=lambda lo, hi: sum(1 for r in get_daily_evaluations(core, notice_user, _date.fromisoformat(lo), _date.fromisoformat(hi))
                                                   if r["paused"]))
                ratchet.start(clock.now())
                line_service.ratchet_level = lambda tx: get_ratchet_level_in_transaction(tx, notice_user)          # step 3
                if obedience is not None:
                    obedience.ratchet_level = _level                                                           # step 6
                if getattr(wiring, "check_ins", None) is not None:
                    wiring.check_ins.ratchet_level = _level                                                    # steps 2, 4, 5
                if getattr(detectors, "hygiene", None) is not None:
                    detectors.hygiene.ratchet_level = _level                                                   # steps 7, 8
                application_service.ratchet_tone = lambda: RATCHET_TONE if _level() >= 1 else None              # step 1
                if getattr(bot, "evening_summary", None) is not None:
                    bot.evening_summary._ratchet = lambda now: get_ratchet_status(core, notice_user, now, _rz)
                bot.ratchet_loop = ratchet.loop(now=clock.now)
                logger.info("The ratchet is active (weeks from Monday 21 Dec; step %s of 8 now).", _level())
            except Exception:
                logger.exception("The ratchet could not be set up; NOT active.")
            # D255 (owner, 2026-12-20, idea 11): while he is unlocked only the training keeps going.
            training_only = None
            if obedience is not None:
                try:
                    from datetime import datetime as _dt5
                    from features.service import get_feature_on as _fon5
                    from obedience.service import get_training_outcomes as _out5
                    from penalty_engine.models import FreezeReason as _FR
                    from training_only.service import TrainingOnly
                    _pen5, _z5 = make_penalty_engine(core), ZoneInfo(config.app_timezone)

                    def _freeze5(now, pen=_pen5):
                        window = pen.get_active_or_frozen_penalty_window()
                        if window is None:
                            return None
                        pen.freeze(window.id, _FR.TRAINING_ONLY, now=now)
                        return window.id

                    def _sessions5(start, end, z=_z5):
                        lo = _dt5.fromisoformat(start).astimezone(z).date().isoformat()
                        hi = _dt5.fromisoformat(end).astimezone(z).date().isoformat()
                        got = [o for o in _out5(core, notice_user, lo, hi).values() if not str(o["catalog_key"]).startswith("training:short:")
                               and o["status"] in ("passed", "skipped", "failed")]
                        return len(got), sum(1 for o in got if o["status"] == "passed")

                    training_only = TrainingOnly(core, user_id=notice_user, unlocked=lambda now: wiring.known_unlocked(now),
                                                 enabled=lambda: _fon5(core, notice_user, "training_only"), freeze=_freeze5,
                                                 resume=lambda wid, now, pen=_pen5: pen.resume(wid, _FR.TRAINING_ONLY, now=now),
                                                 sessions_between=_sessions5)
                    obedience.unlocked_training = training_only.running
                    bot.training_only_loop = training_only.loop(now=clock.now)
                    logger.info("Training-only mode is active (it starts by itself while he is unlocked).")
                except Exception:
                    training_only = None
                    logger.exception("Training-only mode could not be set up; NOT active.")
            # D252 (owner, 2026-12-20, idea 4 as a trial he can switch off): a verified workout earns a tease session (20 min, short 10).
            if obedience is not None and getattr(obedience, "toy", None) is not None:
                try:
                    from features.service import get_feature_on
                    from obedience.service import get_training_outcomes
                    from tease_rewards.service import FEATURE as _TEASE, TeaseRewards
                    from system.dm_actions import ObedienceDm as _TeaseDm
                    _tz = ZoneInfo(config.app_timezone)
                    tease = TeaseRewards(
                        core, user_id=notice_user, outcomes=lambda a, b: get_training_outcomes(core, notice_user, a, b),
                        today=obedience._ports.today, toy=obedience.toy,
                        level=(obedience.toy_levels.level if getattr(obedience, "toy_levels", None) is not None else (lambda: 0.5)),
                        on=lambda: get_feature_on(core, notice_user, _TEASE), clock=clock.now,
                        blocked=lambda now, p=punish, t=training_only: ((p is not None and p.blocked(now))
                                                                         or (t is not None and t.running(now))),   # D255: no tease while unlocked
                        local_clock=lambda dt, z=_tz: dt.astimezone(z).strftime("%a %H:%M"))
                    tease.recover(clock.now())
                    bot.tease_rewards = tease
                    bot.dm_actions["tease"] = _TeaseDm(tease, resolve_user=resolve_user, now=clock.now)
                    bot.tease_rewards_loop = tease.loop(now=clock.now)
                    logger.info("Tease rewards are active (trial; `tease rewards off` switches them off).")
                except Exception:
                    logger.exception("Tease rewards could not be set up; NOT active.")
            # D186 (owner, 2026-12-12): his respect rule; an insult to his keyholder waits for an apology, a second within 7 days gets lines.
            from protocol.respect import RespectRule
            _respect = RespectRule(core, user_id=notice_user, lines_on=line_service.enabled)
            application_service.respect = _respect.before_model
            application_service.respect_owed = _respect.owed                 # D188: she doesn't write first while he owes an apology
        if weekly_review is not None:
            weekly_review.lines_between = line_service.get_lines_between           # work queue Q4
            weekly_review.lines_owed = lambda u=notice_user: line_service.open_lines(u)
            _wcfg = window_config_from(config)
            weekly_review.promises_between = (lambda start, end, cfg=_wcfg: line_service.get_promises_between(
                iso_time(cfg.to_utc(start, dt_time(0, 0))), iso_time(cfg.to_utc(end, dt_time(0, 0)))))    # B2
        from system.dm_actions import ObedienceDm as _LinesDm
        bot.dm_actions["lines"] = _LinesDm(line_service, resolve_user=resolve_user, now=clock.now)          # B1/B2: swats, written request
        if proof_checks is not None:
            # Owner, 2026-11-14: lines on paper, shown as a Chaster task (photo of the sheet with Chaster's code, community review).
            from lines.service import PaperPort
            line_service.paper = PaperPort(
                chaster=proof_checks.chaster, lock_id=proof_checks.ports.lock_id, halted=proof_checks.ports.halted,
                slot_taken=lambda pc=proof_checks, rt=recovery_tasks, ob=obedience: (
                    pc.get_open_check() is not None or (rt is not None and rt.has_open_task())
                    or (ob is not None and (ob.has_open_task(waiting_only=True) or ob.due_now(clock.now())))))
            bot.lines_paper_loop = line_service.paper_loop(clock)
            if obedience is not None:                    # owner, 2026-11-30: a started board task goes ahead of a waiting lines sheet
                obedience.yield_slot = lambda lock, current, now, ls=line_service: ls.yield_sheet(lock, (current or {}).get("id"), now)
            if peer.watch is not None:
                earlier = peer.watch.is_spot_check
                peer.watch.is_spot_check = lambda obs, before=earlier, ls=line_service: before(obs) or ls.is_lines_task(obs.task_id)
        if bot.exemptions is not None:
            bot.exemptions.lines_open = line_service.open_lines
            bot.exemptions.lines_set_since = line_service.get_set_finished_since          # D234
        release_task = getattr(wiring, "release_task", None)
        if release_task is not None and getattr(release_task, "user_id", None) == notice_user:
            # roadmap B4: owed lines hold a release; D292 (owner, 2026-12-24): not while a health break runs, they are still owed after it.
            release_task.release_debt = lambda: 0 if health_break.is_on(clock.now()) else line_service.open_lines(notice_user)
            # Earn the release (owner, 2026-11-15): a token alone no longer plans a release; the day's training session or release lines first.
            training_for_release = getattr(obedience, "training", None) if obedience is not None else None
            from obedience.service import get_training_verified_since
            from release_earning.service import ReleaseEarning
            earning = ReleaseEarning(
                user_id=notice_user, last_spend_at=lambda rt=release_task: rt.engine.get_last_spend_at(rt.user_id),
                training_verified_since=lambda since: get_training_verified_since(core, notice_user, since),
                training_today=(lambda now, tp=training_for_release: tp.is_training_day_now(now)) if training_for_release is not None else (lambda now: False),
                release_lines_done_since=line_service.release_done_since, assign_release_lines=line_service.assign_release,
                remind=(lambda now, ob=obedience, ls=line_service, q=notification_queue, u=notice_user: _remind_release_lines(now, ob, ls, q, u))
                if obedience is not None else None,
                out_now=lambda now, b=bot, u=notice_user: b.exemptions is not None and b.exemptions.in_force_kind(u) is not None)
            earning.resting = health_break.is_on                                          # D292
            release_task.release_earned = earning.hold
            release_task.release_lines_drop = line_service.drop_release_lines            # D284
            # The release window (owner, 2026-11-16; P4, queue B3): 2 hours to relock and send a picture; none = asked to explain.
            if relock_pictures_fn is not None and detectors.signals is not None:
                from infractions.signals import SignalKind as _Kind
                from release_earning.window import ReleaseWindow, session_end
                from system.keyholder_lock_source import get_lock_stayed_locked
                _rw_cfg = window_config_from(config)

                def _raise_overrun(row, now, signals=detectors.signals, domain=config.hygiene_trust_domain or "hygiene"):
                    from infrastructure.time_format import parse_iso as _p
                    signals.raise_signal(user_id=notice_user, kind=_Kind.RELEASE_WINDOW_OVERRUN, subject_id=row["authorization_id"], trust_domain=domain,
                                         now=now, detail="No verification picture within the 2-hour window after a release.",
                                         wearer_text="Your release window ended without a verification picture in Chaster. What happened?",
                                         facts=f"Release confirmed at {row['confirmed_at']}; no verification picture by {row['due_at']} + 10 minutes.",
                                         window=(_p(row["confirmed_at"]), now))

                release_window = ReleaseWindow(core, user_id=notice_user, last_release=lambda rt=release_task: rt.engine.last_confirmed_release(rt.user_id),
                                               pictures=relock_pictures_fn, local_clock=lambda t, c=_rw_cfg: c.local(t).strftime("%H:%M"),
                                               raise_overrun=_raise_overrun,
                                               stayed_locked=lambda a, b, c=core: get_lock_stayed_locked(c, a, b),
                                               open_until=lambda t, c=_rw_cfg: session_end(c, t))
                if getattr(bot, "program", None) is not None:
                    release_window.words = bot.program.release_words
                release_window.enabled = lambda u=notice_user: features.is_on(u, "release_relock")
                bot.release_window_loop = release_window.loop(clock)
        logger.info("Lines are active: every confirmed incident gets lines in the DM.")
    try:
        quiet_windows = quiet_config_from(config)
    except ValueError:
        quiet_windows = None

    def is_quiet(now):
        return quiet_windows is not None and classify(quiet_windows, now) is WindowKind.QUIET

    # Owner, 2026-12-03: the morning Sleep Score screenshot, read by the local vision model (D141, 2026-12-07: the only sleep source; the
    # Apple Health export and its receiver are removed).
    if obedience is not None:
        try:
            from health_data.service import HealthData
            from health_data.sleep_photo import SleepPhoto
            from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL, ollama_reader
            health = HealthData(core, user_id=obedience.user_id, local_date=obedience._ports.today)
            bot.health_data = health
            if getattr(obedience, "training", None) is not None:
                obedience.training.short_night = health.short_night          # hours asleep from the screenshot
            from zoneinfo import ZoneInfo as _Zone
            from features.service import get_feature_on as _sleep_on
            sleep_photo = SleepPhoto(core, health, read=ollama_reader(config.ollama_host, SLEEP_PHOTO_MODEL), today=obedience._ports.today,
                                     local=lambda at, z=_Zone(config.app_timezone): at.astimezone(z),
                                     enabled=lambda: _sleep_on(core, obedience.user_id, "sleep_score"))      # D151: `sleep score off|on`
            sleep_photo.resting = health_break.is_on       # D291
            sleep_photo.withdraw_stale(clock.now())        # before the dispatcher starts: a question left from a morning the PC was off
            application_service.sleep_photo = sleep_photo
            bot.sleep_photo_loop = sleep_photo.loop(clock)
            logger.info("Sleep Score screenshots are read (%s); the bot asks for one each morning.", SLEEP_PHOTO_MODEL)
        except Exception:
            logger.exception("The Sleep Score screenshot could not be set up; NOT active.")
        # D148 (owner, 2026-12-08): his Duolingo streak screenshot, +0.05 a day, a reminder at 20:00, nothing lost without it.
        try:
            from features.service import get_feature_on as _feature_on
            from learning.duolingo import READ_PROMPT as _DP, READ_SCHEMA as _DS, DuolingoStreak
            from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL as _VM, ollama_reader as _reader
            from zoneinfo import ZoneInfo as _Zone2
            duolingo = DuolingoStreak(core, user_id=obedience.user_id, read=_reader(config.ollama_host, _VM, prompt=_DP, schema=_DS),
                                      today=obedience._ports.today, local=lambda at, z=_Zone2(config.app_timezone): at.astimezone(z),
                                      enabled=lambda: _feature_on(core, obedience.user_id, "duolingo"))
            duolingo.resting = health_break.is_on      # D291
            duolingo.remind_tick(clock.now())          # before the dispatcher starts: an earlier day's reminder is taken back
            application_service.duolingo = duolingo
            bot.duolingo_loop = duolingo.loop(clock)
            logger.info("Duolingo streak screenshots count (+0.05 a day); a reminder at 20:00 when none came.")
        except Exception:
            logger.exception("Duolingo could not be set up; NOT active.")
        # D199 (owner, 2026-12-13): a screenshot of a finished workout in his app counts like the Chaster photo of the gym.
        try:
            from system.sleep_photo_wiring import SLEEP_PHOTO_MODEL as _VM3, ollama_reader as _reader3
            from system.dm_actions import ObedienceDm
            from training.screenshot import READ_PROMPT as _WP, READ_SCHEMA as _WS, WorkoutScreenshot
            _plan3 = getattr(obedience, "training", None)
            workout_photo = WorkoutScreenshot(core, user_id=obedience.user_id, read=_reader3(config.ollama_host, _VM3, prompt=_WP, schema=_WS),
                                              today=obedience._ports.today, settle=obedience.screenshot_proof, sessions=obedience.training_dates,
                                              plan=(lambda t=_plan3: t.plan) if _plan3 is not None else None,
                                              log=(lambda text, at, t=_plan3, u=obedience.user_id: getattr(t.log(u, text, at), "text", None)) if _plan3 is not None else None)
            if _plan3 is not None:                       # D286: an older workout's sets, for the day they were done
                workout_photo.log_past = lambda at, line, now, t=_plan3: t.log_past(at, line, reason="his workout app's screenshot", now=now)
            application_service.workout_photo = workout_photo
            bot.dm_actions["workout"] = ObedienceDm(workout_photo, resolve_user=resolve_user, now=clock.now)        # D200: "Yes, log them"
            obedience.screenshots = True
            logger.info("Screenshots of a finished workout count for a training session.")
        except Exception:
            logger.exception("Workout screenshots could not be set up; NOT active.")
    # D116 (owner, 2026-12-05, "On for me too"): milestone cards (days in the lock, tasks done); `milestones off` stops them.
    if config.owner_user_id:
        try:
            from system.milestones_wiring import build_milestones
            bot.milestones_loop = build_milestones(core, user_id=config.owner_user_id, owner_lock=getattr(wiring, "owner_lock", None),
                                                   release_task=getattr(wiring, "release_task", None)).loop(clock)
            logger.info("Milestone cards are active (`milestones off` stops them).")
        except Exception:
            logger.exception("Milestone cards could not be set up; NOT active.")
    # D120 (owner, 2026-12-05: Chaster showed "Your keyholder is inactive ... Unlock now"): the keyholder account's last online time, read
    # through the documented public profile; the owner is told to sign in as it from day 5.
    if (config.owner_user_id and config.chaster_execution_keyholder_user_id and chaster_token_manager is not None
            and not config.chaster_single_account):                  # one account: no separate keyholder account to keep online
        try:
            from chaster.profile_client import ChasterProfileClient
            from system.keyholder_activity import KeyholderActivityWatch
            bot.keyholder_activity_loop = KeyholderActivityWatch(
                owner_user_id=config.owner_user_id, keyholder_user_id=config.chaster_execution_keyholder_user_id,
                connections=chaster_connections, tokens=background_tokens or chaster_token_manager, client=ChasterProfileClient(),
                queue=notification_queue).loop(clock)
            logger.info("Keyholder activity watch is active (warns from day 5 without a sign-in to the keyholder account).")
        except Exception:
            logger.exception("The keyholder activity watch could not be set up; NOT active.")
    # D248 (owner, 2026-12-20): gaming mode. While it runs no request reaches Ollama (the model stays off the GPU); it ends after 2 hours
    # unless he answers "Still playing?" at 1 h 45, and always at a restart.
    if config.owner_user_id or notice_user:
        try:
            from conversation_engine.ollama_adapter import set_model_paused
            from gaming.service import GamingMode, recover_gaming_state
            from system.dm_actions import ObedienceDm as _GamingDm
            _zone = ZoneInfo(config.app_timezone)
            recover_gaming_state(core, clock.now())

            def _unload(host=config.ollama_host, model=config.ollama_model) -> None:
                import requests
                requests.post(f"{host.rstrip('/')}/api/generate", json={"model": model, "keep_alive": 0}, timeout=(5, 30), allow_redirects=False)

            gaming = GamingMode(core, user_id=notice_user, local_clock=lambda dt, z=_zone: dt.astimezone(z).strftime("%H:%M"), unload=_unload,
                                on_end=lambda now, a=application_service: a.answer_later_now(now))
            set_model_paused(lambda g=gaming: g.is_on(clock.now()))
            application_service.gaming = gaming
            bot.dm_actions["gaming"] = _GamingDm(gaming, resolve_user=resolve_user, now=clock.now)
            bot.gaming_loop = gaming.loop(now=clock.now)
            logger.info("Gaming mode is available (say `gaming`; it ends by itself after 2 hours).")
        except Exception:
            logger.exception("Gaming mode could not be set up; NOT active.")
    from system.dm_actions import ObedienceDm as _BreakDm
    bot.dm_actions["healthbreak"] = _BreakDm(health_break, resolve_user=resolve_user, now=clock.now)
    bot.health_break_loop = health_break.loop(now=clock.now)
    if wiring.daily is not None:
        from health_break.service import health_break_between_in_transaction
        from infrastructure.time_format import iso as _hb_iso

        def _rested(start, end, u=health_break.user_id) -> bool:
            with core.transaction() as tx:
                return health_break_between_in_transaction(tx, u, _hb_iso(start), _hb_iso(end))
        wiring.daily.resting_on = _rested
    # Owner, 2026-12-01 ("Make yourself tools to control and correct things ... something like an api"): Claude's queued commands.
    try:
        from system.claude_ops_wiring import build_claude_ops
        from system.penalty_policy import make_penalty_engine as _mpe
        bot.claude_ops_loop = build_claude_ops(
            core, owner_user_id=config.owner_user_id, obedience=obedience, signals=detectors.signals,
            trust_manager=TrustManager(config.db_path, core=core), penalty_engine=_mpe(core),
            honesty_domain=getattr(config, "honesty_trust_domain", None) or "honesty",
            exemptions=getattr(bot, "exemptions", None), lines=getattr(application_service, "lines", None),
            health=getattr(bot, "health_data", None), routine_domain=config.check_in_trust_domain or "routine",
            tokens=True, check_ins=getattr(wiring, "check_ins", None), health_break=health_break).loop(clock)
        logger.info("Claude commands are active: `cli claude run` queues them, the bot carries them out every 30 s.")
    except Exception:
        logger.exception("Claude commands could not be set up; NOT active.")
    owner_dispatcher = NotificationDispatcher(notification_queue, is_quiet=is_quiet, settle=SETTLE, label_for=_heading_for, deliver=_styled_delivery(
        discord=discord_adapter, discord_id_for=message_routes.discord_id_for, router=bot.messaging_router,
        typed=typed_actions if chat_ready else None, now=clock.now))
    owner_dispatcher.voice = lambda n: application_service.in_her_words(n.user_id, n.text, clock.now())     # D190: notices in her words
    if wiring.check_ins is not None:
        application_service.check_ins_today = wiring.check_ins.today_text      # D293
        wiring.check_ins.in_her_words = lambda text, now, u=wiring.check_ins.user_id: application_service.in_her_words(u, text, now, question=True)
        # D188 for him too (owner, 2026-12-12: an improvement reaches everyone who benefits): she writes first once a day in his free time.
        try:
            from features.service import get_feature_on as _chats_on
            from system.conversation_starter import ConversationStarter
            from system.protocol_wiring import window_left_hours_for as _left
            from training_only.service import get_training_only_running as _unlocked_quiet
            _him, _pw = wiring.check_ins.user_id, _left(core)
            _owes = getattr(application_service, "respect_owed", None)
            bot.conversation_starter_loop = ConversationStarter(
                core, user_id=_him, window_config=quiet_config_from(config), write_first=lambda now: application_service.write_first(_him, now),
                enabled=lambda: _chats_on(core, _him, "chats"),
                paused=lambda now: (wiring.vacation is not None and wiring.vacation.is_paused(_him, now)) or _pw(now) is not None
                or (_owes is not None and _owes()) or _unlocked_quiet(core, _him)).loop(clock)      # D310
        except Exception:
            logger.exception("Writing first could not be set up for him; NOT active.")
    bot.notifications = notification_loop(owner_dispatcher, clock, interval_seconds=5.0)     # D322: he is waiting for the toy's notices
    # Phase J2: the watch can produce confirmed Incidents, so the outbox must be drained continuously, not only at start.
    bot.penalty_barrier = wiring.penalty_barrier
    if any(x is not None for x in (wiring.rules_engine, wiring.supervision, wiring.release_task, wiring.check_ins, wiring.daily, peer.watch,
                                   bot.exemptions, detectors.signals)):
        bot.periodic = (core, wiring.rules_engine, wiring.executor, config.chaster_execution_interval_seconds,
                        wiring.supervision, wiring.release_task, wiring.check_ins, wiring.daily, wiring.telemetry)
    if platform is not None and bot.tenant_supervisor is not None:
        # Owner, 2026-11-14: a DM button pressed by an additional wearer goes to THAT wearer's runtime, never to the owner's facade.
        from system.tenant_dm_actions import TenantAwareActions
        from tenancy.router import TenantRouter
        bot.dm_actions = TenantAwareActions(bot.dm_actions, router=TenantRouter(platform.registry), supervisor=bot.tenant_supervisor)
    # Owner, 2026-11-16: the restart script stops a boot-task bot through the instance port (it cannot end that process itself).
    from infrastructure.single_instance import serve_stop_requests

    def _stop_requested() -> None:
        try:
            bot.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(bot.close()))
        except Exception:
            logger.warning("The bot could not close cleanly on a stop request; the process ends now.")
            os._exit(0)

    serve_stop_requests(instance_guard, _stop_requested)
    if os.name == "nt":                       # D280 (live, 2026-12-23): another program on the graphics card hands the replies to the smaller model
        from conversation_engine.ollama_adapter import set_card_busy
        from system.graphics_load import GraphicsLoad
        card = GraphicsLoad()
        card.busy()                            # the first reading, before anyone writes
        set_card_busy(card.busy)
    bot.run(config.discord_token, log_handler=None)


def _hygiene_score(config, core):
    """Owner, 2026-11-14: the owner's hygiene Trust score for the hygiene relock picture, or None when the domain does not exist."""
    domain = getattr(config, "hygiene_trust_domain", None) or "hygiene"

    def read():
        state = TrustManager(config.db_path, core=core).get_domain_state(domain)
        return None if state is None else float(state.score)
    return read


def _owner_lock_id(config, resolver):
    """Owner, 2026-11-14: which lock is the owner's own, for owner-only lock settings (the hygiene relock picture). The recognised lock when a
    lock id is `auto`, else RELEASE_LOCK_ID; None when unknown (then nothing owner-only is applied)."""
    from system.owner_lock import is_auto
    fixed = getattr(config, "release_lock_id", None)
    if resolver is not None:
        return resolver.current
    if fixed and not is_auto(fixed):
        return lambda _now: fixed
    return None


if __name__ == "__main__":
    main()
