"""
application/service.py

ApplicationService.handle_message() is THE boundary between any
adapter (bot/discord_bot.py today) and the rest of this system.
Channel-agnostic in, channel-agnostic out (IncomingMessage ->
OutgoingMessage) -- an adapter never needs to know which domain modules
exist, and this layer never needs to know which channel it's being
called from.

Only calls domain modules through their PUBLIC read APIs
(get_active_or_frozen_penalty_window(), etc.) -- never a
`_*_in_transaction` method, the same boundary every consumer handler in
`system/startup.py` respects for a different reason (transactional
self-containment there; here, simply because those methods are not
this layer's to call).
"""

from __future__ import annotations

from uuid import uuid4

import functools
import logging
import re
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from ai.identity_catalog import IDENTITY_CATALOG, get_identity
from advanced_mode.models import (
    ActiveModeTransitionExistsError,
    MinimumTimeInAdvancedNotMetError,
    ModeTransitionInterruptedByPenaltyWindowError,
    ModeTransitionNotConfirmableError,
    ModeTransitionSourceModeMismatchError,
    ModeTransitionStatus,
    NoActiveModeTransitionError,
    OperatingMode,
    is_lowering,
)
from advanced_mode.repository import AdvancedMode, AdvancedModeAdministration
from application.models import ActionSpec, EmbedField, EmbedSpec, IncomingMessage, OutgoingMessage, more_follows
from application.onboarding_service import OnboardingService
from application.router import CommandRouter, RequestContext
from conversation_engine.ollama_adapter import model_paused
from conversation_engine.engine import ConversationEngine
from conversation_engine.fallback import FallbackReason, render_fallback
from conversation_engine.models import ResponseCategory, UnknownIdentityError
from infrastructure.time_format import iso, parse_iso
from application.progress import is_progress_query, read_progress, render_progress
from application.natural_queries import CAPABILITIES_TEXT, COMMANDS_TEXT, asks_which_incident, read_only_command
from training.service import is_log_message as _is_log_message
from application.reply_guard import finish_reply
from application.review_consent_query import is_review_consent_query
from application.terms_notice import TERMS_NOTICE
from application.user_service import UserService
from chaster.models import ConnectionStatus
from chaster.repository import ChasterConnectionRepository, ChasterOAuthStateRepository
from chaster.oauth_client import ChasterOAuthClient
from chaster.lock_client import ChasterLockApiError, ChasterLockClient
from chaster.llm_tools import (
    ChasterToolOutcome, ChasterToolOutcomeKind, is_chaster_status_query, mentions_lock_topic,
)
from chaster.status_context import build_chaster_chat_context
from chaster.presentation import lock_status_text, lock_time_remaining, lock_title
from chaster.token_manager import (
    ChasterNotConnectedError,
    ChasterReauthorizationRequiredError,
    ChasterRefreshUnavailableError,
    ChasterTokenManager,
)
from goal_management.repository import GoalManager
from infrastructure.text import typed
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import apply_transition as _apply_transition
from notifications.queue import enqueue_in_transaction as _enqueue
from infrastructure.decision_log import decision
from infrastructure.pass_errors import log_fallback
from iron_contract.vacation import MAX_LEAD_DAYS as VACATION_MAX_LEAD_DAYS
from iron_contract.vacation import MAX_VACATION_DAYS as VACATION_MAX_DAYS
from lock_state.models import LockKnowledgeState, LockReportStatus
from lock_state.repository import LockState, LockStateAdministration
from penalty_engine.repository import PenaltyEngine
from penalty_engine.window import remaining_active_hours, target_active_hours
from recovery_plan.repository import RecoveryPlanManager
from task_catalog.models import TaskInstanceRole
from task_catalog.repository import TaskCatalog
from task_runtime.repository import (
    TaskAssignmentConcurrencyError,
    TaskAssignmentNotFoundError,
    TaskAssignmentReferentialIntegrityError,
    TaskAssignmentTransitionError,
    TaskNotEligibleError,
    TaskRuntime,
    TaskRuntimeAdministration,
    TaskTemplateNotFoundForAssignmentError,
)
from task_runtime.selection import select_eligible_template
from trust_manager.repository import TrustManager

logger = logging.getLogger("ai_coach_keyholder.application")

# Phase G6: `forget all` is a two-step command; the second step is `yes` within this window.
FORGET_CONFIRM_WINDOW = timedelta(minutes=5)
FORGET_ALL_WARNING = ("This will permanently delete your psychological profile and revoke sharing consent: your Coaching Memory, the coach's proposals and commitments and all "
                      "behavioral telemetry about you are erased, and research sharing is switched off with an erase request to the research server. "
                      "Reply `yes` within 5 minutes to confirm; anything else cancels.")


def requires_unlocked(*, always: bool = False):
    """Phase G6, the Iron Contract: the handler runs only while the user is known to be unlocked (iron_contract.guard.IronContract.refusal).
    `always=True` applies even where the contract was not disclosed (vacations need "unlocked" by their own rules). Never put this on a consent,
    safety or erasure command (philosophy 2.5, 2.3)."""
    def wrap(handler):
        @functools.wraps(handler)
        def inner(self, ctx):
            refusal = self._iron_refusal(ctx, always=always)
            return refusal if refusal is not None else handler(self, ctx)
        return inner
    return wrap


def _joined(parts) -> str | None:
    """D189: the notes of several messages, each once, in order; None when there are none."""
    out = []
    for part in parts:
        for note in (part or "").split("\n\n"):
            if note.strip() and note not in out:
                out.append(note)
    return "\n\n".join(out) or None


OPENER_CUE = "(No new message from the user. You are writing to them first.)"
OPENER_NOTE = ("You are writing to the user first, unprompted, because you like hearing from them. One or two short sentences: pick up the most recent concrete thing they "
               "told you about their life (plans, family, work, something they made or did; in the notes or the conversation above) and ask one question about it, "
               "the way a friend would. Mind when they told you: what they were about to do hours ago is over by now, so ask how it went, never how it is going, "
               "and don't offer to help with it, you aren't there; a workout or a task only if they told you nothing else. No task, "
               "no deadline, no photo, nothing about the release or the timer, no reminder of a duty, and no stock greeting like \"Hey there\".")
OPENER_ELSE = "Write about something else entirely: nothing about their body, health, pain or how they are feeling."
_HELD_LOCK = threading.Lock()


def _delete_waiting(tx, ids: list[str]) -> None:
    for waiting_id in ids:
        tx.execute("DELETE FROM waiting_messages WHERE id = ?", (waiting_id,))
# D205 (live, 2026-12-14: a wearer's question met a model that was still loading and got "I can't generate a response right now"). For another
# wearer (`answer_later` on), the model is asked once more; if it still can't, nothing is sent and `answer_later_now` answers on a later tick.
LATER_EVERY = timedelta(minutes=2)
LATER_FOR = timedelta(hours=12)
# D211 (owner, 2026-12-15: "build the quiet-hours hold for caught-up replies"): a wearer's evening message, caught up only when the bot came back
# in their night, was answered at 23:30 their time and woke them. A reply to a message this much older than the moment it is answered waits, in the
# notification queue, for the end of their quiet hours when it is quiet for them now. Wired for other wearers only (`late_in_quiet`).
LATE_AFTER = timedelta(minutes=10)
HELD_FOR = timedelta(minutes=10)                # D189: a message held longer than this (a transport failed half-way) is not answered
OPENED_FOR = timedelta(hours=12)                # D188: how long the keyholder's first message is still what their next one may answer
CODE_SAID_FOR = timedelta(minutes=10)          # D179: how long a fixed reply is still what the next message reacts to
CHECK_IN_RECEIVED_WITHOUT_MODEL = "Got your check-in answer, it's recorded. I can't say more right now; give me a minute and talk to me again."
# D203 (live, 2026-12-14: a wearer said the bot never acknowledges a check-in; the model chatted about the content of each answer instead)
CHECK_IN_RECEIVED = "Check-in received."

# Live, 2026-11-12: a confession of edging during a hygiene opening got "Good for you, taking care of your hygiene needs", and an earlier one was
# saved to memory the wrong way round ("without edging"). On a turn that reads as owning up, the model gets this note as the last thing before the
# message, the turn is plain (no goal proposal, nothing saved to memory) and the card under the reply is what records it.
# D293 (live, 2026-12-24): "Did you register a check-in today?" and a bare "Check in" are answered from the records. Another day, a count or a
# check-in to come is no question about today's.
_ADDRESS = r"(?:(?:hi|hey|hello|good morning|miss|mistress|sir|master|maam|please|so|and|ok|okay) )*"
_CHECK_IN_WORD = r"(?:(?:photo|picture|morning|daily) )?check ?ins?"
_CHECK_IN_ASK = re.compile(_ADDRESS + r"(?:did|have|has|was|is|were|are)(?! (?:not )?(?:we|they)\b)(?: (?!yesterday|week|month|tomorrow|next|later|more|another|other|why|when|how)[a-z]+){1,5}? "
                           + _CHECK_IN_WORD + r"(?: (?!yesterday|week|month|tomorrow|next|later|more|another|other|why|when|how|tonight|last|on|monday|tuesday|wednesday|thursday|friday|"
                           r"saturday|sunday)[a-z]+){0,5}")
_CHECK_IN_ALONE = re.compile(_ADDRESS + r"(?:(?:my|a|the) )?" + _CHECK_IN_WORD + r"(?: (?:please|now|today|mistress|miss|sir|master))*")


def _asked_plainly(text: str) -> str:
    """Lower case, no punctuation ("check-in" becomes "check in"), one space between words."""
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("’", "'").replace("'", "")).split())


PHOTO_UNAVAILABLE = "Photo check-ins are not available on this bot."
WEEKLY_UNAVAILABLE = "The weekly review is not available on this bot."
PHOTO_ON = ("Photo check-ins are on. Now and then, at a random moment in your free time, I'll ask for a verification picture in Chaster, "
            "with 2 hours to take it. The picture stays on Chaster and its community review; I only see that it arrived. No picture by the "
            "deadline counts as a missed check-in. How often depends on how reliably you keep to things: fewer as you do. `photo check-ins off` stops them any time.")

CONFESSION_NOTE = (
    "THIS MESSAGE: the user is owning up to using a hygiene opening for something other than hygiene (such as edging or touching themselves). "
    "That broke the rule of the opening. Never praise it and never call it hygiene or self-care. React as their keyholder: say plainly what they "
    "did, that you are not pleased, and that telling you was the right thing. Two or three sentences, no lecture, no new goal. Do not mention any "
    "card, record or consequence."
)
# D196 (live, 2026-12-12: a confession of coming got the hygiene note, which says he misused a hygiene opening): coming without permission has its own.
CAGED_CONFESSION_NOTE = (
    "THIS MESSAGE: the user is owning up to coming without your permission (while locked, or while the cage was off for an exemption). That broke "
    "your rule. Never praise it and never treat it as a joke. React as their keyholder: say plainly what they did, that you are not pleased, and "
    "that telling you was the right thing. Two or three sentences, no lecture, no new goal. Do not mention any card, record or consequence."
)


# D297: lines written one per message, many at once: one count at the end instead of "1 counted, 19 to go", "1 counted, 18 to go", ...
_LINES_COUNTED = re.compile(r"(\d+) counted(?:, (\d+) to go|\. That's all of them\. Good)\.")


def _with_line(outgoing: OutgoingMessage, line: OutgoingMessage | None) -> OutgoingMessage:
    """The reply with one fixed line under it (D161)."""
    if line is None or not line.text:
        return outgoing
    return replace(outgoing, text=f"{outgoing.text}\n\n{line.text}", actions=tuple(outgoing.actions) + tuple(line.actions))


class ApplicationService:
    def __init__(
        self, db_path: str | Path, *, core: CoreDatabase | None = None,
        conversation_engine: ConversationEngine | None = None,
        lock_state: LockState | None = None, task_runtime: TaskRuntime | None = None,
        task_catalog: TaskCatalog | None = None,
        chaster_connections: ChasterConnectionRepository | None = None,
        chaster_oauth_client: ChasterOAuthClient | None = None,
        chaster_token_manager: ChasterTokenManager | None = None,
        check_in_listener=None,
        channel_service=None,
        coaching_memory=None, conditioning=None, telemetry=None, research=None, iron_contract=None, vacation=None,
        owner_user_id: str | None = None, review_consent_reply=None, coach=None, exemption_reply=None, clock=None,
    ) -> None:
        self.db_path = Path(db_path)
        self._core = core if core is not None else CoreDatabase(self.db_path)
        self._conversation_engine = conversation_engine  # DI only -- never constructed here
        # Optional callable(user_id, text, now): lets the supervision check-in service see a free-text
        # reply. Called only for messages that are neither commands nor Chaster status questions.
        self._check_in_listener = check_in_listener
        # Optional messaging.channel_service.ChannelPreferenceService: the user's choice between Discord and Chaster chat.
        self._channel_service = channel_service
        # Phase F2: the user's own Coaching Memory (view / erase) and Progressive Conditioning switch.
        self._coaching_memory = coaching_memory
        self._conditioning = conditioning
        # Phase G1: the user's own Behavioral Telemetry (view counts / erase); behavioral_telemetry.store.TelemetryStore by injection.
        self._telemetry = telemetry
        # Phase G4: the user's own research-export switch (behavioral_telemetry.research.ResearchPreferences by injection).
        self._research = research
        # Phase G6: the Iron Contract guard (iron_contract.guard.IronContract) and vacations (iron_contract.vacation.VacationService), by injection.
        self._iron_contract = iron_contract
        self._vacation = vacation
        self._pending_forget: dict[str, datetime] = {}       # user id -> until when `yes` confirms `forget all` (in memory)
        # Phase J1: the owner (the wearer of the connected account's locks) also sees community review and penalty-window progress.
        self._owner_user_id = owner_user_id.strip() if owner_user_id and owner_user_id.strip() else None
        # Phase J1 slice 2: callable() -> OutgoingMessage with the community review consent overview and its buttons (owner only;
        # system/review_consent_dm.py, injected by the bot). Decisions are button presses, never this text path.
        self._review_consent_reply = review_consent_reply
        # Phase J3: system.coach_dm.CoachDm by injection: `guidance(...)` for a turn, `present(...)` for its cards. A coach failure never touches a reply.
        self._coach = coach
        # Callable(user_id, text, now) -> OutgoingMessage | None: the exemption entry point (exemptions/service.py, injected by the bot). The word opens the
        # buttons; the buttons commit. Deterministic and BEFORE any model.
        self._exemption_reply = exemption_reply
        # Owner, 2026-11-29: Callable(user_id, text, now) -> OutgoingMessage | None, set by the bot: he mentions plans (a date, friends) and
        # today's task is open, so he gets the "I have plans" button. Only an offer; the press commits.
        self.plans_offer = None
        self.alone_answer = None                                   # D216: "I'm alone now" answers the open alone question
        self.todays_tasks = None              # (user_id, now) -> obedience.get_obedience_today rows (owner's bot; live 2026-11-30)
        self.exemption_until = None           # D219: (user_id, now) -> "Fri 06:49" while a wear exemption is in force (no daily task then)
        # Set by the bot after the detectors are built: an object with `capture(user_id, text, now) -> OutgoingMessage | None` (the wearer's answer to a
        # detector's question, after they pressed Explain or Appeal) and `forget_words(user_id)`. Deterministic routing, before any model.
        self.explanations = None
        # Owner, 2026-11-12 (option A): (user_id, text, now) -> (card text, buttons) or None, when the wearer seems to own up to something.
        self.self_reports = None
        # Photo check-ins (owner, 2026-11-13): supervision.photo_check_ins.PhotoCheckInSwitch, set by the bot when they can work at all.
        self.photo_check_ins = None
        self.check_ins_today = None                # D293: callable(user_id, now) -> str | None, set by the wiring (supervision/checkins.py `today_text`)
        # Weekly review (roadmap slice 5): weekly_review.service.WeeklyReview, set by the bot when the coach is active.
        self.weekly_review = None
        # Brat taming B2 (owner, 2026-11-14): lines.service.LineService; a DM holding the owed sentence is counted before any model.
        self.lines = None
        self.fact_check = None                  # D285: (reply, at) -> the records' answer when the reply denies what they show, or None
        self.ratchet_tone = None                 # D254: `() -> str | None`, the ratchet's step 1 (a stricter tone); set by the wiring
        self.silence = None                      # D312: silence.service.Silence of an additional wearer
        self.health_break = None                 # D290: health_break.service.HealthBreak
        self.gaming = None                       # D248: gaming.service.GamingMode, the owner's "gaming" / "gaming off"
        self.respect = None             # D186: protocol.respect.RespectRule.before_model, right before the conversation (owner only)
        self.sleep_photo = None         # health_data.sleep_photo.SleepPhoto (owner, 2026-12-03): a Sleep Score screenshot in a DM
        self.duolingo = None            # learning.duolingo.DuolingoStreak (D148, owner 2026-12-08): a Duolingo streak screenshot
        self.workout_photo = None       # training.screenshot.WorkoutScreenshot (D199, owner 2026-12-13): a screenshot of a finished workout
        # Work queue Q4c (owner, 2026-11-15): training.service.TrainingPlan; `log squat 105 4x9` is recorded before any model.
        self.training_log = None
        self.training_extra = None      # `extra training` (owner, 2026-11-16)
        self.toy_command = None  # `run toy [minutes]` (owner, 2026-11-23): obedience.service.ObedienceTasks.toy_command
        self.extra_task_command = None  # `extra task [at HH:MM]` (owner, 2026-11-16): obedience.service.ObedienceTasks.extra_task_command
        self.release_status = None      # Proposal A (owner, 2026-11-16): system.release_status.ReleaseStatus.answer, before any model
        self.opt_outs = None                     # opt_outs.service.OptOuts (G3, owner 2026-11-15): switch-offs wait 24 h while locked
        self.proof_switch = None                 # slice 8 (Q9): proof_checks.service.ProofChecks.set_switch, for an additional wearer only
        self.held_lock = None                    # () -> ChasterProviderObservation | None: the keyholder's view of the owner's lock (bug fix 2026-11-16)
        self.held_lock_clock = lambda at: at.strftime("%d %b %H:%M UTC")
        # D161 (live, 2026-12-10): a wearer who joined over Chaster has no connection of their own and needs none; the keyholder reads their lock.
        # "How long have I been locked?" got "Chaster Account Not Connected. Use `chaster connect`". Set for such a wearer only.
        self.lock_read_by_keyholder = False
        self.held_lock_days = None               # D161: `(now)` -> days this lock has run, for "how long have I been locked?"
        self.stop_word = None                    # D161: `(user_id, text, now)` -> reply to a safeword, before anything else (another wearer)
        self.seal_check = None                   # D168: system/seal_check.py SealCheck; a photo is read only while a check is open
        self.everyday = None                     # D161: `(user_id, text, now)` -> reply to a request in ordinary words (system/wearer_everyday.py)
        self.noticed = None                      # D161: `(user_id, text, now)` -> one line saying what was saved from a message that goes to the model
        self.protocol_gate = None                # protocol.service.ProtocolLadder.gate: fixed replies before the model (owner, 2026-11-16)
        self.features_command = None             # features.service.Features.command: `features`, `<feature> off|on` (owner, 2026-11-16)
        self.gear_command = None                 # obedience.service.ObedienceTasks.gear_command: `gear`, `gear add <piece>` (owner, 2026-11-15)
        self.next_steps = None                  # D157 (system.wearer_next_steps): (text | None) -> the set-up steps still open for another wearer
        self.custom_tasks_command = None         # custom_tasks.service.CustomTasks.command: `limits ...`, `tasks`, `task approve <n>` (another wearer, 2026-11-17)
        # (user_id, text, now) -> OutgoingMessage | None: the wearer's reason for an exemption, when one was asked for (exemptions/service.py).
        self.exemption_reason = None
        # (text, now) -> 'hygiene' | 'caged' | None: the same deterministic reading, asked before the model so the reply is a keyholder's
        # reaction (CONFESSION_NOTE, CAGED_CONFESSION_NOTE). D196: 'caged' only when coming counts at that moment.
        self.confession_check = None
        self._clock = clock                                  # only a button press needs it: a message brings its own time

        self.user_service = UserService(self.db_path, core=self._core)
        self.onboarding_service = OnboardingService(self.db_path, core=self._core)
        self.trust_manager = TrustManager(self.db_path, core=self._core)
        self.penalty_engine = PenaltyEngine(self.db_path, core=self._core)
        self.recovery_plan = RecoveryPlanManager(self.db_path, core=self._core)
        self.goal_management = GoalManager(self.db_path, core=self._core)
        self.advanced_mode = AdvancedMode(self.db_path, core=self._core)
        self.advanced_mode_admin = AdvancedModeAdministration(self.db_path, core=self._core)
        # lock_state/task_runtime/task_catalog: Slice D's own production
        # composition root (bot/discord_bot.py) constructs these ONCE and
        # passes the SAME read instances here AND into the new
        # ConversationEngine context providers -- no duplicate state
        # owners. The self-construction fallback below exists only for
        # backward compatibility with existing tests that construct
        # ApplicationService(db_path, core=core) without these params;
        # it must never diverge in behavior from the DI path, since both
        # ultimately wrap the same `core`.
        self.lock_state = lock_state if lock_state is not None else LockState(self.db_path, core=self._core)
        self.lock_state_admin = LockStateAdministration(self.db_path, core=self._core)
        self.task_catalog = task_catalog if task_catalog is not None else TaskCatalog(self.db_path, core=self._core)
        self.task_runtime = task_runtime if task_runtime is not None else TaskRuntime(self.db_path, core=self._core)
        self.task_runtime_admin = TaskRuntimeAdministration(self.db_path, core=self._core)

        # CHASTER-01A: chaster_states always constructable (needs no
        # config -- no encryption, no client secret); chaster_connections/
        # chaster_oauth_client are genuinely optional -- DI only, never
        # self-constructed here, since doing so would require a master
        # encryption key / OAuth client credentials this layer has no
        # business sourcing itself (bot/discord_bot.py's own composition
        # root is where Config is read). If either is None, `chaster
        # connect` replies that Chaster integration is not configured,
        # rather than raising.
        self.chaster_states = ChasterOAuthStateRepository(self.db_path, core=self._core)
        self.chaster_connections = chaster_connections
        self.chaster_oauth_client = chaster_oauth_client
        # Self-healing token handling (refresh before expiry, refresh +
        # retry once on HTTP 401). Only constructible when both the
        # connection store and the OAuth client exist.
        if chaster_token_manager is None and chaster_connections is not None and chaster_oauth_client is not None:
            chaster_token_manager = ChasterTokenManager(connections=chaster_connections, oauth_client=chaster_oauth_client)
        self.chaster_token_manager = chaster_token_manager
        # ChasterLockClient needs no credentials/config to construct
        # (just the two confirmed endpoints) -- always available,
        # unlike chaster_oauth_client above, matching lock_state's own
        # self-construction pattern rather than chaster_oauth_client's
        # genuinely-optional one.
        self.chaster_lock_client = ChasterLockClient()

        self.router = CommandRouter()
        self._held: dict[str, list[tuple[str, str | None, bool, datetime]]] = {}   # D189: user -> messages answered with the next one
        self._opened: dict[str, tuple[str, datetime]] = {}                    # D188: user -> (the keyholder's first message, when)
        self._code_said: dict[str, tuple[str, datetime] | None] = {}        # D179: user -> (the last reply, when), when code wrote it
        self._register_commands()

    def handle_message(self, incoming: IncomingMessage) -> OutgoingMessage:
        """
        The single entry point every adapter calls. Never raises --
        any exception from user resolution, onboarding, or routing is
        caught, logged, and turned into a safe, generic reply. An
        adapter still wraps its OWN call to this method in its own
        try/except too (defense in depth, the same layering this
        project already uses elsewhere -- e.g. `consume_event()`'s
        dedup plus `UNIQUE(completion_id)` as a second, independent
        guard) in case this method's own plumbing (e.g. opening the
        DB) fails before any of this function's own code runs.

        Onboarding (docs/architecture/user_onboarding_technical_design.md)
        takes priority over normal command routing: an incomplete
        user's message is always interpreted as an onboarding answer
        (or shown the current onboarding prompt, for a brand-new user's
        first-ever message), never matched against the command table --
        a new user is never required to already know a command like
        `help` before onboarding has even asked them anything.
        """
        try:
            user = self.user_service.get_or_create_user(
                incoming.channel, incoming.external_user_id, now=incoming.received_at,
            )
            return self._handle_for(user, incoming)
        except Exception:
            logger.exception("ApplicationService.handle_message failed for channel=%r", incoming.channel)
            return OutgoingMessage(text="Something went wrong on my side. Please try again in a moment.")

    def _open_steps(self, text: str | None = None) -> str | None:
        try:
            return self.next_steps(text)
        except Exception:
            logger.exception("The open set-up steps could not be read; the message is handled without them.")
            return None

    def _handle_for(self, user, incoming: IncomingMessage) -> OutgoingMessage:
        """D179 (live, 2026-12-11): the model never sees what code answered, so "What?" right after a fixed reply was answered as if it had never been sent. A short
        plain one is remembered for the next message only; cards, buttons and lock data are not."""
        reply = self._reply_for(user, incoming)
        if not reply.held and not more_follows.get() and self.__dict__.get("_held"):
            reply = self._answer_held(user, reply, incoming.received_at)       # D189: the messages before this one, answered by the model
        reply = self._one_count(user.id, reply)
        plain = not reply.from_model and reply.embed is None and not reply.actions and 0 < len(reply.text) <= 300
        self._code_said[user.id] = (reply.text, incoming.received_at) if plain else None
        return self._wait_for_morning(user, incoming, reply)

    def _one_count(self, user_id: str, reply: OutgoingMessage) -> OutgoingMessage:
        """D297: while more of their messages follow, a bare line count waits; the last one says the sum."""
        waiting = self.__dict__.setdefault("_counted", {})
        found = _LINES_COUNTED.fullmatch(reply.text or "") if not reply.held else None
        before = waiting.get(user_id)                                    # (how many so far, how many to go)
        if found is not None:
            total = int(found[1]) + (before[0] if before else 0)
            if found[2] is not None and more_follows.get():
                waiting[user_id] = (total, int(found[2]))
                return OutgoingMessage(text="", held=True)
            waiting.pop(user_id, None)
            return replace(reply, text=f"{total}{reply.text[len(found[1]):]}")
        if before is None or more_follows.get():
            return reply
        waiting.pop(user_id, None)
        count = f"{before[0]} counted, {before[1]} to go."
        return OutgoingMessage(text=count) if reply.held or not reply.text else replace(reply, text=f"{reply.text}\n\n{count}")

    def _wait_for_morning(self, user, incoming: IncomingMessage, reply: OutgoingMessage) -> OutgoingMessage:
        """D211: a late reply in the wearer's quiet hours goes to the notification queue (it waits for their morning); nothing is sent now."""
        late_in_quiet, clock = self.__dict__.get("late_in_quiet"), self.__dict__.get("late_clock")
        if late_in_quiet is None or clock is None or reply.held or not (reply.text or "").strip():
            return reply
        try:
            now = clock()
            if now - incoming.received_at < LATE_AFTER or not late_in_quiet(now):
                return reply
            from obedience.service import reports_task_done
            if reply.from_model and reports_task_done(incoming.text):
                # Live, 2026-12-22: "I am done with the Task" from the evening got "I don't see a photo yet" in the morning, after "Your task was
                # verified." The verdict on the task answers it.
                decision("conversation", "A caught-up report of a finished task gets no late reply; the task's own result answers it.")
                return OutgoingMessage(text="", held=True)
            key = f"conversation:morning:{user.id}:{incoming.external_message_id or incoming.received_at.isoformat()}"

            def write(tx, _s) -> None:
                if _LINES_COUNTED.search(reply.text) is not None:           # D297: an older count that still waits says nothing any more
                    tx.execute("DELETE FROM notifications WHERE user_id = ? AND status = 'pending' AND attempts = 0 AND dedupe_key LIKE 'conversation:morning:%' "
                               "AND text GLOB '[0-9]* counted, [0-9]* to go.'", (user.id,))
                _enqueue(tx, user_id=user.id, kind="settings", dedupe_key=key, text=reply.text, embed=reply.embed, actions=reply.actions, now=now)

            _apply_transition(self._core, write=write)
        except Exception:
            logger.exception("A late reply could not wait for the morning; it is sent now.")
            return reply
        decision("conversation", "A reply to a message caught up in the wearer's quiet hours waits for their morning.")
        return OutgoingMessage(text="", held=True)

    def in_her_words(self, user_id: str, text: str, now: datetime, *, question: bool = False) -> str | None:
        """D190 (owner, 2026-12-12: automated messages "should have a touch from the bot"): `text`, which code wrote, in the keyholder's own words, or None
        (the caller sends the original). A notice keeps every fact (conversation_engine/voice.py); a check-in question stays a question. Nothing of it enters
        the working memory. Never raises."""
        from application.reply_guard import reveals_internals
        from conversation_engine.structured_output import hints_at_release
        from conversation_engine.voice import NOTICE_NOTE, QUESTION_NOTE, adds_a_remark, keeps_the_facts, keeps_the_question
        if self._conversation_engine is None or not isinstance(text, str) or not text.strip():
            return None
        try:
            preferences, created = self.onboarding_service.get_or_create_preferences(user_id, now=now)
            if created or not self.onboarding_service.is_complete(preferences) or preferences.identity_id is None:
                return None
            cue = f"(No new message from the user. {'Your check-in question' if question else 'The message to say in your own words'}:)\n\n{text}"
            response = self._conversation_engine.generate_response(subject_key=user_id, current_user_message=cue, language="en",
                                                                   identity_id=preferences.identity_id, now=now,
                                                                   extra_system_context=QUESTION_NOTE if question else NOTICE_NOTE,
                                                                   remember_exchange=False)
        except Exception:
            logger.exception("A message could not be put into the keyholder's words; the original goes.")
            return None
        said = (response.text or "").strip().strip('"').strip()
        if (not said or said == render_fallback(FallbackReason.GENERATION_UNAVAILABLE).text or reveals_internals(said)
                or (hints_at_release(said) and not hints_at_release(text))):
            return None
        if not (keeps_the_question(text, said) if question else keeps_the_facts(text, said) and not adds_a_remark(text, said)):
            decision("voice", "Her words did not keep the facts; the original goes.", question=question)
            return None
        return said

    def write_first(self, user_id: str, now: datetime) -> str | None:
        """D188 (system/conversation_starter.py): the keyholder's first message of a conversation, written by the model with the usual guardrails, or None.
        Nothing of it enters the working memory; their next message is told about it (`_just_said`). Never raises."""
        from application import first_message
        from application.reply_guard import reveals_internals
        if self._conversation_engine is None:
            return None
        try:
            preferences, created = self.onboarding_service.get_or_create_preferences(user_id, now=now)
            if created or not self.onboarding_service.is_complete(preferences) or preferences.identity_id is None:
                return None
            resting = self.health_break if getattr(self, "health_break", None) is not None and self.health_break.user_id == user_id else None
            rest = resting.tone(now) if resting is not None else None             # D307 (live, 2026-12-27): only her answers knew it, not what she starts
            core, clock = getattr(self, "_core", None), getattr(self, "held_lock_clock", None)
            told = first_message.get_told(core, now) if core is not None else None                          # D326: code knows what is recent
            base = f"{OPENER_NOTE}\n\n{first_message.note(told, now, clock)}" if told is not None else OPENER_NOTE
            more: list[str] = []
            for _try in range(3 if told is not None else 2):
                note = "\n\n".join((base, *more))
                response = self._conversation_engine.generate_response(subject_key=user_id, current_user_message=OPENER_CUE, language="en", identity_id=preferences.identity_id,
                                                                       now=now, extra_system_context=f"{note}\n\n{rest}" if rest else note, remember_exchange=False)
                ails = bool(rest) and resting.brings_it_up(response.text or "", now)
                if not ails and (told is None or not first_message.wrong_time(response.text or "", told, now, clock)):
                    break
                extra = OPENER_ELSE if ails else first_message.OPENER_TODAY
                if extra not in more:
                    more.append(extra)
            else:
                decision("conversation_starter", "Her first message kept speaking of the health break or of something long over; it is not sent.")
                return None
        except Exception:
            logger.exception("The keyholder's first message could not be written; maybe on the next try.")
            return None
        text = (response.text or "").strip()
        if not text or text == render_fallback(FallbackReason.GENERATION_UNAVAILABLE).text or reveals_internals(text):
            return None
        self._opened[user_id] = (text, now)
        return text

    def _just_said(self, user_id: str, now: datetime) -> str | None:
        said = self._code_said.get(user_id)
        if said is None or now - said[1] > CODE_SAID_FOR:
            opened = getattr(self, "_opened", {}).pop(user_id, None)
            if opened is None or now - opened[1] > OPENED_FOR:
                return None
            return (f"Earlier today you wrote to the user first: \"{opened[0]}\" Their message may be the answer to it; react to it as such, and don't ask the "
                    "same again.")
        return (f"Your own last message to the user, right before theirs, was: \"{said[0]}\" They may be reacting to it: answer with that in mind, explain it in your own words if they "
                "didn't understand it, and don't repeat it.")

    def _reply_for(self, user, incoming: IncomingMessage) -> OutgoingMessage:
        # D288 (live, 2026-12-23): a phone's "I’m alone" matched none of the patterns written with '. One place for every matcher after this.
        incoming = replace(incoming, text=typed(incoming.text))
        try:
            from application.secret_text import SECRET_REPLY, looks_like_secret
            if looks_like_secret(incoming.text):
                # Live, 2026-12-05: a pasted bearer token reached the model and its history. Code answers; nothing else sees it.
                logger.warning("A message that looked like a password or token was answered by code; the model never saw it.")
                return OutgoingMessage(text=SECRET_REPLY)
            preferences, was_created = self.onboarding_service.get_or_create_preferences(
                user.id, now=incoming.received_at,
            )

            if was_created:
                # A brand-new user's first-ever message is never itself
                # treated as an answer -- they haven't been asked
                # anything yet.
                return self.onboarding_service.prompt_for(preferences)

            if not self.onboarding_service.is_complete(preferences):
                result = self.onboarding_service.process_message(preferences, incoming.text, now=incoming.received_at)
                steps = self._open_steps() if self.next_steps is not None and self.onboarding_service.is_complete(
                    self.onboarding_service.get_or_create_preferences(user.id, now=incoming.received_at)[0]) else None
                return replace(result.reply, text=f"{result.reply.text}\n\n{steps}") if steps else result.reply
            # Live, 2026-12-10: a new wearer's question about the next step got a deep breath from the model.
            if self.next_steps is not None and not incoming.images and (steps := self._open_steps(incoming.text or "")) is not None:
                return OutgoingMessage(text=steps)

            context = RequestContext(user=user, now=incoming.received_at, external_message_id=incoming.external_message_id)
            if incoming.pictures_unread and (not (incoming.text or "").strip() or (self.seal_check is not None and self.seal_check.is_open(incoming.received_at))):
                from system.seal_check import UNREADABLE_FILE
                return OutgoingMessage(text=UNREADABLE_FILE)
            if incoming.images and self.seal_check is not None:
                read = self.seal_check.handle(tuple(incoming.images), incoming.received_at)
                if read is not None:
                    return OutgoingMessage(text=read) if isinstance(read, str) else read
            if incoming.images and self.sleep_photo is not None:
                read = self.sleep_photo.handle(user.id, tuple(incoming.images), incoming.received_at)
                if read is not None:
                    return OutgoingMessage(text=read)
            if incoming.images and self.duolingo is not None:
                read = self.duolingo.handle(user.id, tuple(incoming.images), incoming.received_at)
                if read is not None:
                    return OutgoingMessage(text=read)
            if incoming.images and self.workout_photo is not None:
                read = self.workout_photo.handle(user.id, tuple(incoming.images), incoming.received_at)
                if read is not None:
                    return read if isinstance(read, OutgoingMessage) else OutgoingMessage(text=read)
            if incoming.images:
                logger.info("A DM with %d picture(s) was not a Sleep Score, a Duolingo streak or a workout; only its text is handled.", len(incoming.images))
                if not (incoming.text or "").strip():                     # D168: a picture alone gets an answer, never a guess about what it shows
                    return OutgoingMessage(text=self.unread_picture)
            confirmed = self._confirm_pending_forget(incoming.text, context)
            if confirmed is not None:
                return confirmed
            forget = self._forget_one(incoming.text, context)
            if forget is not None:
                return forget
            if self.stop_word is not None:
                stopped = self._asked(self.stop_word, user.id, incoming)
                if stopped is not None:
                    self._forget_waiting(user.id)                       # D189: nothing that waited is answered after a safeword
                    return stopped
            vacation = self._vacation_schedule(incoming.text, context)
            if vacation is not None:
                return vacation
            result = self.router.route(incoming.text, context)
            if result.matched:
                return result.outgoing

            # Owner, 2026-11-13: after "what is it for?" the next message is the reason for an exemption, decided by the judge. Live, "I need to be
            # unlocked till evening" got the lock status and "I need 10 hours" got the model's own refusal.
            if self.exemption_reason is not None:
                try:
                    reason_reply = self.exemption_reason(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The exemption reason could not be taken; the message is handled normally.")
                    reason_reply = None
                if reason_reply is not None:
                    return reason_reply

            said = " ".join((incoming.text or "").lower().split())
            if self.explanations is not None and said in ("findings", "my findings", "open findings") and hasattr(self.explanations, "open_cards"):
                return self.explanations.open_cards(user.id)          # D147: his open findings again, with their buttons
            if self.explanations is not None and asks_which_incident(incoming.text) and hasattr(self.explanations, "recent_incidents"):
                return self.explanations.recent_incidents(user.id, incoming.received_at)
            if self.proof_switch is not None and said in ("proof checks off", "proof checks on"):
                # Loophole fix 2026-11-16: switching spot checks off waits like the other switch-offs while locked (G3); on is immediate.
                if self.opt_outs is not None:
                    if said.endswith("on"):
                        self.opt_outs.withdraw(user.id, "proof_checks", incoming.received_at)
                    else:
                        waiting = self.opt_outs.request_off(user.id, "proof_checks", incoming.received_at)
                        if waiting is not None:
                            return OutgoingMessage(text=waiting)
                return OutgoingMessage(text=self.proof_switch(user.id, said.endswith("off"), incoming.received_at))

            if self.features_command is not None:
                try:
                    feature_reply = self.features_command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("A feature switch could not be changed; the message is handled normally.")
                    feature_reply = None
                if feature_reply is not None:
                    return OutgoingMessage(text=feature_reply) if isinstance(feature_reply, str) else feature_reply

            if self.gear_command is not None and (incoming.text or "").strip().lower().split()[:1] == ["gear"]:
                try:
                    gear_reply = self.gear_command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The gear list could not be changed; the message is handled normally.")
                    gear_reply = None
                if gear_reply is not None:
                    return OutgoingMessage(text=gear_reply) if isinstance(gear_reply, str) else gear_reply

            if self.custom_tasks_command is not None:
                try:
                    custom_reply = self.custom_tasks_command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The limits or own tasks could not be handled; the message is handled normally.")
                    custom_reply = None
                if custom_reply is not None:
                    return OutgoingMessage(text=custom_reply)

            if self.toy_command is not None:
                try:
                    toy_reply = self.toy_command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The toy could not be started; the message is handled normally.")
                    toy_reply = None
                if toy_reply is not None:
                    return toy_reply if isinstance(toy_reply, OutgoingMessage) else OutgoingMessage(text=toy_reply)

            if self.extra_task_command is not None:
                try:
                    extra_task_reply = self.extra_task_command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("An extra task could not be planned; the message is handled normally.")
                    extra_task_reply = None
                if extra_task_reply is not None:
                    return OutgoingMessage(text=extra_task_reply)

            if self.release_status is not None:
                try:
                    status_reply = self.release_status(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("What holds the release could not be read; the message is handled normally.")
                    status_reply = None
                if status_reply is not None:
                    return status_reply

            if self.training_extra is not None:
                try:
                    extra_reply = self.training_extra(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("An extra training session could not be planned; the message is handled normally.")
                    extra_reply = None
                if extra_reply is not None:
                    return extra_reply

            if self.training_log is not None and _is_log_message(incoming.text):
                try:
                    logged = self.training_log(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("A training log could not be recorded; the message is handled normally.")
                    logged = None
                if logged is not None:
                    return logged

            if self.health_break is not None:
                try:
                    break_reply = self.health_break.command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("A message about the health break could not be read; it is handled normally.")
                    break_reply = None
                if break_reply is not None:
                    return break_reply

            if self.gaming is not None:
                try:
                    gaming_reply = self.gaming.command(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("A gaming-mode command failed; the message is handled normally.")
                    gaming_reply = None
                if gaming_reply is not None:
                    return gaming_reply

            if self.lines is not None:
                try:
                    lines_reply = self.lines.take(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("Lines could not be counted; the message is handled normally.")
                    lines_reply = None
                if lines_reply is not None:
                    return lines_reply

            if _CHECK_IN_ASK.fullmatch(_asked_plainly(incoming.text)):
                today = self._check_ins_today_text(user.id, incoming.received_at)
                if today is not None:
                    return OutgoingMessage(text=today)

            # Deterministic guardrail, BEFORE any model: a natural-language
            # question about the user's Chaster lock is answered by the
            # same read-only path as `chaster status` (embed, or a clear
            # not-connected / reconnect / unavailable / not-configured
            # embed). It does not depend on CHASTER_LLM_TOOLS_ENABLED, on
            # the model supporting tools, or on the model being up, so a
            # model can never improvise manual commands for it.
            if is_chaster_status_query(incoming.text):
                return self._answer_chaster_status_question(context)

            # Phase J1: "show my progress" / "how am I doing?" -- answered from real records, never by the model, never with Trust.
            if is_progress_query(incoming.text):
                return self._answer_progress(context)

            # Phase J1 slice 2: "who can see my photos?" / "stop community review" -> the consent overview with buttons (owner only).
            if self._review_consent_reply is not None and self._is_owner(context) and is_review_consent_query(incoming.text):
                return self._answer_review_consent()

            if self.explanations is not None:
                answered = self.explanations.capture(user.id, incoming.text, incoming.received_at)
                if answered is not None:
                    return answered

            # Bug fix 2026-11-16: the protocol gate comes after a detector explanation is captured (an explanation that argues must still be
            # recorded, or the incident would be confirmed for silence) and before hygiene / exemption requests (rung 2 asks properly).
            if self.protocol_gate is not None:
                try:
                    fixed = self.protocol_gate(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The protocol gate failed; the message is handled normally.")
                    fixed = None
                if fixed is not None:
                    # Bug fix 2026-11-16: a fixed reply (pushback, asking properly, the calm check) still answers an open check-in, or arguing
                    # would quietly become a missed check-in.
                    self._notify_check_in(user.id, incoming.text, incoming.received_at)
                    return OutgoingMessage(text=fixed)

            if self._exemption_reply is not None:
                exemption = self._exemption_reply(user.id, incoming.text, incoming.received_at)
                if exemption is not None:
                    return exemption
            about_lines = None
            if self.lines is not None:                              # D296: "I have written the lines, and I'm ready for my task"
                try:
                    about_lines = self.lines.written_claim(user.id, incoming.text)
                except Exception:
                    logger.exception("Whether the lines were written could not be read; the message goes on as usual.")
            if self.alone_answer is not None:
                try:
                    alone = self.alone_answer(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The alone answer failed; the message goes on as usual.")
                    alone = None
                if alone is not None:
                    alone = alone if isinstance(alone, OutgoingMessage) else OutgoingMessage(text=alone)
                    return alone if about_lines is None else replace(alone, text=f"{about_lines}\n\n{alone.text}")
            if about_lines is not None:
                self._notify_check_in(user.id, incoming.text, incoming.received_at)
                return OutgoingMessage(text=about_lines)
            if self.plans_offer is not None:
                try:
                    offer = self.plans_offer(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The plans offer failed; the message goes on as usual.")
                    offer = None
                if offer is not None:
                    self._notify_check_in(user.id, incoming.text, incoming.received_at)     # review 2026-11-30: the answer still counts
                    return offer

            if self.everyday is not None:
                answered = self._asked(self.everyday, user.id, incoming)
                if answered is not None:
                    self._notify_check_in(user.id, incoming.text, incoming.received_at)     # it may be the answer to a check-in as well
                    return answered

            # Zero-Command UX: a natural question for a read-only command gets that command's own answer, from real records.
            command = read_only_command(incoming.text)
            if command is not None:
                routed = self.router.route(command, context)
                if routed.matched:
                    return routed.outgoing

            check_in_reply = self._notify_check_in(user.id, incoming.text, incoming.received_at)
            if not check_in_reply and _CHECK_IN_ALONE.fullmatch(_asked_plainly(incoming.text)):
                today = self._check_ins_today_text(user.id, incoming.received_at)
                if today is not None:
                    return OutgoingMessage(text=today)

            respect = None
            if self.respect is not None:                                # D186: after an insult, the conversation waits for an apology
                try:
                    respect = self.respect(user.id, incoming.text, incoming.received_at)
                except Exception:
                    logger.exception("The respect rule failed; the message is handled normally.")
                if respect is not None and respect.reply is not None:
                    self._forget_waiting(user.id)                       # D189: what waited is not answered during the silence either
                    return OutgoingMessage(text=respect.reply)

            kept = self._asked(self.noticed, user.id, incoming) if self.noticed is not None else None     # before the model, so it knows it too

            if self._conversation_engine is None:
                return OutgoingMessage(text=self.router.unrecognized_text())

            if preferences.identity_id is None:
                return OutgoingMessage(text=render_fallback(FallbackReason.MISSING_REQUIRED_CONTEXT).text)

            chat_context = self._chaster_chat_context(incoming.text, context)
            if kept is not None and kept.actions:                       # D165: the reply must not ask the same thing, nor say that it is done
                asks = f"Right below your reply the app itself asks the user: \"{kept.text}\" Do not ask that yourself and do not say it is done; react to the message only."
                chat_context = asks if chat_context is None else f"{chat_context}\n\n{asks}"
            if incoming.images or incoming.pictures_unread:             # D168: the chat model never saw it, so it must not act as if it had
                unseen = "The user attached a picture to this message. You cannot see it. Do not describe or judge it; if it matters, say that you can't see pictures."
                chat_context = unseen if chat_context is None else f"{chat_context}\n\n{unseen}"
            if respect is not None and respect.note is not None:
                chat_context = respect.note if chat_context is None else f"{chat_context}\n\n{respect.note}"
            if more_follows.get() and not (kept is not None and kept.actions) and not incoming.images:
                self._hold(user.id, incoming.text, chat_context, check_in_reply, incoming.received_at)
                return OutgoingMessage(text="", held=True)
            earlier = self._take_held(user.id)
            parts = [e[0] for e in earlier] + [incoming.text]
            if earlier:                                                  # D189: their quick messages get one answer
                incoming = replace(incoming, text="\n\n".join(parts))
                chat_context = _joined([e[1] for e in earlier] + [chat_context])
                check_in_reply = check_in_reply or next((e[2] for e in earlier if e[2]), False)
            return self._converse(user, preferences, incoming, chat_context, check_in_reply, kept, parts=parts)
        except Exception:
            logger.exception("ApplicationService.handle_message failed for channel=%r", incoming.channel)
            return OutgoingMessage(text="Something went wrong handling that. It's been logged.")

    def _converse(self, user, preferences, incoming: IncomingMessage, chat_context: str | None, check_in_reply: bool, kept,
                  parts: list[str] | None = None, later: bool = False) -> OutgoingMessage:
        """The model's reply to `incoming` (D189: one or several messages in one text, `parts`). Never raises. D196 (live, 2026-12-12: "I just
        came" then "I'm sorry" were joined, and the whole-message reading of a confession saw neither): each message is read on its own."""
        parts = parts or [incoming.text]
        try:
            confession = next((kind for kind in (self._is_confession(p, incoming.received_at) for p in parts) if kind), None)
            if confession:
                note = CAGED_CONFESSION_NOTE if confession == "caged" else CONFESSION_NOTE
                chat_context = note if chat_context is None else f"{chat_context}\n\n{note}"
            tone = None
            if getattr(self, "ratchet_tone", None) is not None:
                try:
                    tone = self.ratchet_tone()
                except Exception:
                    log_fallback(logger, "The ratchet's tone could not be read; the reply goes without it.")
                    tone = None
            if tone:
                chat_context = tone if chat_context is None else f"{chat_context}\n\n{tone}"
            if getattr(self, "health_break", None) is not None and user.id == self.health_break.user_id:
                try:
                    rest = self.health_break.tone(incoming.received_at)
                except Exception:
                    log_fallback(logger, "The health break could not be read; the reply goes without it.")
                    rest = None
                if rest:
                    chat_context = rest if chat_context is None else f"{chat_context}\n\n{rest}"
            if getattr(self, "silence", None) is not None and user.id == self.silence.user_id:
                try:
                    back = self.silence.tone(incoming.received_at)
                except Exception:
                    log_fallback(logger, "Whether they were silent could not be read; the reply goes without it.")
                    back = None
                if back:
                    chat_context = back if chat_context is None else f"{chat_context}\n\n{back}"
            context_kwargs: dict = (
                {"extra_system_context": chat_context, "remember_exchange": True} if chat_context is not None else {}
            )
            just_said = self._just_said(user.id, incoming.received_at)
            if just_said is not None:
                context_kwargs["just_said"] = just_said
            guidance = None if confession else self._coach_guidance(user.id, incoming.text, incoming.received_at, check_in_reply)
            if guidance:
                context_kwargs["coach_guidance"] = guidance
            try:
                response = self._conversation_engine.generate_response(
                    subject_key=user.id, current_user_message=incoming.text,
                    language="en", identity_id=preferences.identity_id,
                    now=incoming.received_at, **context_kwargs,
                )
            except UnknownIdentityError:
                # A stored identity_id that no longer matches any catalog
                # entry -- same deterministic fallback as identity_id is
                # None, not the generic top-level error path; this is a
                # "missing required context" situation, not a bug crash.
                return OutgoingMessage(text=render_fallback(FallbackReason.MISSING_REQUIRED_CONTEXT).text)
            unavailable = render_fallback(FallbackReason.GENERATION_UNAVAILABLE).text
            paused = model_paused()                                      # D248: gaming mode; the owner's replies wait too
            if (paused or getattr(self, "answer_later", False)) and response.text == unavailable:
                response = response if paused else self._conversation_engine.generate_response(                 # D205: once more; a model that was loading may be there now
                    subject_key=user.id, current_user_message=incoming.text, language="en", identity_id=preferences.identity_id,
                    now=incoming.received_at, **context_kwargs)
                if response.text == unavailable:
                    if not later:
                        self._wait_for_the_model(user.id, incoming.text, chat_context, incoming.received_at)
                        decision("conversation", "The model could not answer; the message is answered later.")
                    if later:
                        return OutgoingMessage(text="", held=True)
                    if check_in_reply:
                        return _with_line(OutgoingMessage(text=CHECK_IN_RECEIVED), kept)
                    return kept if kept is not None and kept.text else OutgoingMessage(text="", held=True)
            embed = self._embed_from_tool_outputs(response.tool_outputs, now=incoming.received_at)
            if check_in_reply and response.text == unavailable:
                # Live, 2026-11-12: a check-in answer met a model that was still loading and got only "I can't generate a response". It was
                # recorded all the same, so the user is told so instead of being left to wonder.
                return self._with_self_report(_with_line(OutgoingMessage(text=CHECK_IN_RECEIVED_WITHOUT_MODEL), kept), user.id, incoming.text, incoming.received_at,
                                              parts=parts)
            said = finish_reply(response.text, incoming.text, confession=bool(confession), task_open=self._task_open(user.id, incoming.received_at))
            if getattr(self, "health_break", None) is not None and user.id == self.health_break.user_id:
                try:
                    said = self.health_break.without_asking(said, incoming.text or "", incoming.received_at)      # D307
                except Exception:
                    log_fallback(logger, "The health break could not be read; the reply stays as it is.")
            if self.fact_check is not None and (right := self.fact_check(response.text, incoming.received_at)) is not None:
                decision("conversation", "The reply denied what the records show; the records answered instead.")
                said = right
            if check_in_reply == "answered" and said:
                said = f"{CHECK_IN_RECEIVED} {said}"
            reply = self._with_coach_cards(OutgoingMessage(text=said, embed=embed), user.id, incoming.text, response, bool(check_in_reply), incoming.received_at)
            reply = self._with_self_report(_with_line(reply, kept), user.id, incoming.text, incoming.received_at, parts=parts)
            # Only the model's own words are restored after a restart; a fallback text is not the model speaking.
            return replace(reply, from_model=getattr(response.response_category, "value", None) != "error_fallback")
        except Exception:
            logger.exception("The model's reply failed.")
            return OutgoingMessage(text="Something went wrong handling that. It's been logged.")

    def _hold(self, user_id: str, text: str, chat_context: str | None, check_in_reply: bool, at: datetime) -> None:
        with _HELD_LOCK:
            self.__dict__.setdefault("_held", {}).setdefault(user_id, []).append((text, chat_context, check_in_reply or False, at))

    def _take_held(self, user_id: str) -> list[tuple[str, str | None, bool, datetime]]:
        """D189: what this user wrote that waits for an answer, oldest first; anything older than HELD_FOR is dropped (a transport that failed half-way)."""
        with _HELD_LOCK:
            held = self.__dict__.setdefault("_held", {}).pop(user_id, [])
        if not held:
            return []
        newest = held[-1][3]
        return [h for h in held if newest - h[3] <= HELD_FOR]

    def _wait_for_the_model(self, user_id: str, text: str, chat_context: str | None, at: datetime) -> None:
        _apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "INSERT INTO waiting_messages (id, user_id, text, chat_context, received_at) VALUES (?, ?, ?, ?, ?)",
            (str(uuid4()), user_id, text, chat_context, iso(at))))

    def _forget_waiting(self, user_id: str) -> None:
        """After a safeword or a silence nothing that waited is answered (D189)."""
        self._take_held(user_id)
        _apply_transition(self._core, write=lambda tx, _s: tx.execute("DELETE FROM waiting_messages WHERE user_id = ?", (user_id,)))

    def answer_later_now(self, now: datetime) -> int:
        """D205: messages the model could not answer get their answer now, as a message of its own; the ones it still can't answer wait for the
        next try (at most every LATER_EVERY, for LATER_FOR). Returns how many were answered. Never raises."""
        if now - self.__dict__.get("_later_tried", datetime.min.replace(tzinfo=now.tzinfo)) < LATER_EVERY:
            return 0
        self._later_tried = now
        batches: dict[str, list] = {}
        with self._core.transaction() as tx:                                # D295: kept in the database, so a restart loses nothing
            rows = tx.fetch_all("SELECT * FROM waiting_messages ORDER BY received_at, rowid")
        stale = []
        for r in rows:
            at = parse_iso(r["received_at"])
            if now - at > LATER_FOR:
                stale.append(r["id"])
            else:
                batches.setdefault(r["user_id"], []).append((r["text"], r["chat_context"], at, r["id"]))
        if stale:
            _apply_transition(self._core, write=lambda tx, _s: _delete_waiting(tx, stale))
        answered = 0
        for user_id, items in batches.items():
            try:
                user = self.user_service.get_user(user_id)
                preferences, _created = self.onboarding_service.get_or_create_preferences(user_id, now=now)
                incoming = IncomingMessage(channel="later", external_user_id=user_id, text="\n\n".join(e[0] for e in items), received_at=items[-1][2])
                answer = self._converse(user, preferences, incoming, _joined([e[1] for e in items]), False, None, parts=[e[0] for e in items], later=True)
            except Exception:
                logger.exception("A message that waited for the model could not be answered; it waits for the next try.")
                answer = OutgoingMessage(text="", held=True)
            if answer.held or not (answer.text or "").strip():
                continue
            key = f"conversation:later:{user_id}:{items[-1][2].isoformat()}"
            def write(tx, _s, a=answer, k=key, u=user_id, ids=[e[3] for e in items]):
                _delete_waiting(tx, ids)
                _enqueue(tx, user_id=u, kind="settings", dedupe_key=k, text=a.text, actions=a.actions, now=now)

            _apply_transition(self._core, write=write)
            decision("conversation", "A message the model could not answer earlier was answered.")
            answered += 1
        return answered

    def _answer_held(self, user, reply: OutgoingMessage, now: datetime) -> OutgoingMessage:
        """D189: their last message of a batch was answered by code, so the ones before it get the model's answer now, as one more message."""
        earlier = self._take_held(user.id)
        if not earlier:
            return reply
        try:
            preferences, _created = self.onboarding_service.get_or_create_preferences(user.id, now=now)
            incoming = IncomingMessage(channel="held", external_user_id=user.id, text="\n\n".join(e[0] for e in earlier), received_at=earlier[-1][3])
            answer = self._converse(user, preferences, incoming, _joined([e[1] for e in earlier]), any(e[2] for e in earlier), None,
                                    parts=[e[0] for e in earlier])
        except Exception:
            logger.exception("Messages that waited for an answer could not be answered.")
            return reply
        if not (answer.text or "").strip():
            return reply
        return replace(reply, followups=tuple(reply.followups) + (answer,))

    def _asked(self, hook, user_id: str, incoming: IncomingMessage) -> OutgoingMessage | None:
        """One of the D161 hooks; a failure only means the message is handled normally."""
        try:
            said = hook(user_id, incoming.text, incoming.received_at)
        except Exception:
            logger.exception("A request in ordinary words could not be handled; the message is handled normally.")
            return None
        return OutgoingMessage(text=said) if isinstance(said, str) else said

    unread_picture = ("I can't tell what that picture is for. I can read a screenshot of your Sleep Score or your Duolingo streak, when you use those. For anything else, "
                      "tell me in words.")

    def handle_message_as(self, user_id: str, text: str, now, *, external_message_id: str | None = None, images: tuple[bytes, ...] = (),
                          pictures_unread: int = 0) -> OutgoingMessage:
        """The Chaster channel in full (owner, 2026-11-28: "a message from the wearer's own Chaster account may do everything a Discord DM
        can"). The caller (the Chaster poll) has already checked that the message came from the account paired with `user_id`; from here it is
        handled exactly like a Discord DM: onboarding, commands, check-in replies, the conversation. Never raises."""
        try:
            user = self.user_service.get_user(user_id)
            if user is None:
                return OutgoingMessage(text="I don't know you yet.")
            return self._handle_for(user, IncomingMessage(channel="chaster", external_user_id=user_id, text=text, received_at=now,
                                                          external_message_id=external_message_id, images=tuple(images), pictures_unread=pictures_unread))
        except Exception:
            logger.exception("ApplicationService.handle_message_as failed.")
            return OutgoingMessage(text="Something went wrong on my side. Please try again in a moment.")

    def handle_conversation_only(self, user_id: str, text: str, now) -> OutgoingMessage | None:
        """Entry for text that arrives over an UNTRUSTED channel (Chaster chat). It is conversation input and nothing else:
        never matched against commands, never an onboarding answer, never a check-in reply, never a status shortcut. Returns None
        (no reply) for a user who has not finished onboarding or has no identity, and also on any failure. Replies are plain text."""
        try:
            if self._conversation_engine is None or not isinstance(text, str) or not text.strip():
                return None
            preferences, was_created = self.onboarding_service.get_or_create_preferences(user_id, now=now)
            if was_created or not self.onboarding_service.is_complete(preferences) or preferences.identity_id is None:
                return None
            response = self._conversation_engine.generate_response(
                subject_key=user_id, current_user_message=text, language="en",
                identity_id=preferences.identity_id, now=now, allow_side_data=False,   # untrusted channel: never stored as memory
            )
            return OutgoingMessage(text=response.text)
        except UnknownIdentityError:
            return None
        except Exception:
            logger.exception("ApplicationService.handle_conversation_only failed.")
            return None

    def _is_confession(self, text: str, now=None) -> str | None:
        """'hygiene' or 'caged' when this one message owns up, else None (a check that only says True reads as 'hygiene')."""
        if self.confession_check is None:
            return None
        try:
            kind = self.confession_check(text, now)
        except Exception:
            logger.exception("The confession check failed; this turn is ordinary conversation.")
            return None
        return kind if kind in ("hygiene", "caged") else ("hygiene" if kind is True else None)

    def _with_self_report(self, outgoing: OutgoingMessage, user_id: str, text: str, now, parts: list[str] | None = None) -> OutgoingMessage:
        """The reply stays the model's; a question card is added under it, for the first of `parts` (D196) that owns up. Never raises: a failure
        only means no card."""
        if self.self_reports is None:
            return outgoing
        card = None
        for part in (parts or [text]):
            try:
                card = self.self_reports(user_id, part, now)
            except Exception:
                logger.exception("The self-report card could not be offered.")
                return outgoing
            if card is not None:
                break
        if card is None:
            return outgoing
        card_text, actions = card
        return replace(outgoing, text=f"{outgoing.text}\n\n{card_text}", actions=tuple(outgoing.actions) + tuple(actions))

    def _check_ins_today_text(self, user_id: str, now: datetime) -> str | None:
        """D293: today's check-ins from the records, or None (then the model answers)."""
        if self.check_ins_today is None:
            return None
        try:
            return self.check_ins_today(user_id, now)
        except Exception:
            logger.exception("Today's check-ins could not be read; the message is handled normally.")
            return None

    def _notify_check_in(self, user_id: str, text: str, now) -> bool:
        """Best effort and never raises: a check-in problem must not break a conversation. True when the message answered a check-in."""
        if self._check_in_listener is None:
            return False
        try:
            got = self._check_in_listener(user_id, text, now)
            return got if got is True or got == "answered" else False
        except Exception:
            logger.exception("Check-in listener failed; the message is handled normally.")
            return False

    def _coach_guidance(self, user_id: str, text: str, now, check_in_reply: bool) -> str | None:
        if self._coach is None:
            return None
        try:
            return self._coach.guidance(user_id, text, now, check_in_reply=check_in_reply)
        except Exception:
            logger.exception("The coach guidance failed; this turn is ordinary conversation.")
            return None

    def _with_coach_cards(self, outgoing: OutgoingMessage, user_id: str, user_message: str, response, check_in_reply: bool, now) -> OutgoingMessage:
        if self._coach is None:
            return outgoing
        try:
            return self._coach.present(outgoing, user_id=user_id, outcome=response.proposal_outcome, check_in_reply=check_in_reply, now=now,
                                       user_message=user_message)
        except Exception:
            logger.exception("The coach cards failed; the reply goes out without them.")
            return outgoing

    # -------------------------------------------------------------------
    # Explicit, limited command set (per this phase's own scope --
    # not a natural-language router, not full Coach/Keyholder reasoning)
    # -------------------------------------------------------------------

    def _register_commands(self) -> None:
        self.router.register("help", "Show this list of commands", self._handle_help)
        self.router.register("help all", "Every command, with what it does", self._handle_help_all)
        self.router.register("commands", "", self._handle_help, listed=False)
        self.router.register("status", "Show the current penalty window, if any", self._handle_status)
        self.router.register("preferences", "Show your saved language/AI voice/personality choices", self._handle_preferences)
        self.router.register("mode", "Show your current operating mode and any pending transition", self._handle_mode_status)
        self.router.register("mode status", "Show your current operating mode and any pending transition", self._handle_mode_status)
        self.router.register(
            "mode request advanced",
            "Request switching to Advanced Mode (needs a full 24h uninterrupted wait, then a separate second confirmation)",
            self._handle_mode_request_advanced,
        )
        self.router.register(
            "mode request standard",
            "Request switching to Standard Mode (from Advanced: 30+ days there first and only while unlocked; then a 24h wait and a separate "
            "second confirmation)",
            self._handle_mode_request_standard,
        )
        self.router.register(
            "mode request beginner",
            "Request switching down to Beginner Mode (only while unlocked; a 24h wait and a separate second confirmation)",
            self._handle_mode_request_beginner,
        )
        self.router.register("mode cancel", "Cancel your pending mode transition request", self._handle_mode_cancel)
        self.router.register(
            "mode confirm",
            "Give final confirmation for a pending mode transition, once eligible -- must be a separate message from the original request",
            self._handle_mode_confirm,
        )
        self.router.register_family("mode", invalid_handler=self._handle_mode_invalid)

        self.router.register("lock status", "Show your current reported lock status", self._handle_lock_status)
        self.router.register("lock report locked", "Report yourself as locked", self._handle_lock_report_locked)
        self.router.register("lock report unlocked", "Report yourself as unlocked", self._handle_lock_report_unlocked)
        self.router.register_family("lock", invalid_handler=self._handle_lock_invalid)

        self.router.register("task request", "Request a new eligible task, if you don't already have an active one", self._handle_task_request)
        self.router.register("task active", "Show your currently active task, if any", self._handle_task_active)
        self.router.register("task complete", "Mark your active task as completed", self._handle_task_complete)
        self.router.register("task cancel", "Cancel your active task", self._handle_task_cancel)
        self.router.register_family("task", invalid_handler=self._handle_task_invalid)

        self.router.register("chaster connect", "Connect your Chaster account", self._handle_chaster_connect)
        self.router.register("chaster status", "Check your Chaster lock status", self._handle_chaster_status)
        self.router.register("chaster disconnect", "Remove your Chaster connection from this bot", self._handle_chaster_disconnect)
        self.router.register_family("chaster", invalid_handler=self._handle_chaster_invalid)

        self.router.register("memory", "Show what the coach remembers about you (Coaching Memory)", self._handle_memory)
        self.router.register("forget all", "Erase everything in your Coaching Memory and your behavioral telemetry", self._handle_forget_all)
        self.router.register("telemetry", "Show what behavioral telemetry is recorded about you", self._handle_telemetry)
        self.router.register("vacation", "Show your planned or running vacation (pause mode)", self._handle_vacation_status)
        self.router.register("vacation status", "Show your planned or running vacation (pause mode)", self._handle_vacation_status)
        self.router.register("vacation cancel", "Cancel a planned vacation that has not started (only while unlocked)", self._handle_vacation_cancel)
        self.router.register("vacation end", "End a running vacation now", self._handle_vacation_end)
        self.router.register("research status", "Show whether your pseudonymized telemetry is shared for research", self._handle_research_status)
        self.router.register("research on", "Share pseudonymized numeric telemetry with the owner's research server", self._handle_research_on)
        self.router.register("research off", "Stop research sharing and ask the server to erase what was sent", self._handle_research_off)
        self.router.register_family("research", invalid_handler=self._handle_research_status)
        self.router.register("conditioning status", "Show whether Progressive Conditioning is on for you", self._handle_conditioning_status)
        self.router.register("conditioning off", "Stop Progressive Conditioning from increasing (it stays at its current level)",
                             self._handle_conditioning_off)
        self.router.register("conditioning on", "Let Progressive Conditioning continue", self._handle_conditioning_on)
        self.router.register("photo check-ins", "Show whether photo check-ins are on", self._handle_photo_status)
        self.router.register("photo check-ins on", "Agree to photo check-ins: now and then a verification picture in Chaster", self._handle_photo_on)
        self.router.register("photo check-ins off", "Stop photo check-ins (an open one never counts as missed)", self._handle_photo_off)
        self.router.register_family("conditioning", invalid_handler=self._handle_conditioning_status)
        self.router.register("weekly review", "Show whether the Sunday evening review of your week is on", self._handle_weekly_status)
        self.router.register("weekly review on", "Get the review of your week on Sunday evening", self._handle_weekly_on)
        self.router.register("weekly review off", "Stop the Sunday evening review of your week", self._handle_weekly_off)

        self.router.register("channel status", "Show where the bot sends its messages (Discord or Chaster chat)", self._handle_channel_status)
        self.router.register("channel discord", "Send the bot's messages to Discord (the default)", self._handle_channel_discord)
        self.router.register("channel chaster", "Send the bot's messages to your Chaster chat instead (opt-in)", self._handle_channel_chaster)
        self.router.register_family("channel", invalid_handler=self._handle_channel_invalid)

        # Owner, 2026-11-13 (roadmap slice 3b): the wearer's persona, changeable after onboarding. Voice only, never rules, Trust or tokens.
        self.router.register("persona", "List the 15 personas; `persona <name>` and then `persona <name> confirm` switches", self._handle_persona_list)
        for entry in IDENTITY_CATALOG:
            self.router.register(f"persona {entry.identity_id}", "", lambda ctx, e=entry: self._handle_persona_ask(ctx, e), listed=False)
            self.router.register(f"persona {entry.identity_id} confirm", "", lambda ctx, e=entry: self._handle_persona_set(ctx, e), listed=False)

    def _handle_persona_list(self, ctx: RequestContext) -> OutgoingMessage:
        preferences, _created = self.onboarding_service.get_or_create_preferences(ctx.user.id, now=ctx.now)
        lines = ["Personas (all of them keep your key; they differ in how):"]
        for entry in IDENTITY_CATALOG:
            mark = "  <- yours" if entry.identity_id == preferences.identity_id else ""
            lines.append(f"{entry.default_name}: {entry.archetype}{mark}")
        lines.append("Send `persona <name>` to switch.")
        return OutgoingMessage(text="\n".join(lines))

    def _handle_persona_ask(self, ctx: RequestContext, entry) -> OutgoingMessage:
        preferences, _created = self.onboarding_service.get_or_create_preferences(ctx.user.id, now=ctx.now)
        if preferences.identity_id == entry.identity_id:
            return OutgoingMessage(text=f"{entry.default_name} already holds your key.")
        return OutgoingMessage(text=(f"Switch to {entry.default_name} ({entry.archetype})? Only the voice changes: your rules, Trust, tokens and "
                                     f"everything else stay as they are. Send `persona {entry.identity_id} confirm` to switch."))

    def _handle_persona_set(self, ctx: RequestContext, entry) -> OutgoingMessage:
        if not self.onboarding_service.change_identity(ctx.user.id, entry.identity_id, now=ctx.now):
            return OutgoingMessage(text="Finish setup first, then you can switch.")
        return OutgoingMessage(text=f"Done. {entry.default_name} holds your key now.")

    def _is_owner(self, ctx: RequestContext) -> bool:
        return self._owner_user_id is not None and ctx.user.id == self._owner_user_id

    def _answer_review_consent(self) -> OutgoingMessage:
        try:
            return self._review_consent_reply()
        except Exception:
            logger.exception("Building the community review consent overview failed.")
            return OutgoingMessage(text="I could not read your locks on Chaster right now, so I cannot show your community review "
                                        "settings. Please try again in a few minutes.")

    def _answer_progress(self, ctx: RequestContext) -> OutgoingMessage:
        assignment = self.task_runtime.get_active_assignment(ctx.user.id)
        title = None
        if assignment is not None:
            template = self.task_catalog.get_template(assignment.template_id, assignment.template_version)
            title = self._present_title(template.title if template is not None else None)
        is_owner = self._is_owner(ctx)
        snapshot = read_progress(self._core, user_id=ctx.user.id, now=ctx.now, active_task_title=title, include_reviews=is_owner,
                                 vacation=self._vacation)
        if is_owner:
            snapshot = replace(snapshot, penalty_running=self.penalty_engine.get_active_or_frozen_penalty_window() is not None)
        return OutgoingMessage(text=render_progress(snapshot))

    def _handle_help(self, ctx: RequestContext) -> OutgoingMessage:
        return OutgoingMessage(text=CAPABILITIES_TEXT + "\n\n" + COMMANDS_TEXT)

    def _handle_help_all(self, ctx: RequestContext) -> OutgoingMessage:
        lines = [f"- `{command}`: {description}" for command, description in self.router.listing() if description]
        return OutgoingMessage(text="**Every command**\n" + "\n".join(lines) + "\n\nPlus the ones in `help`: `log`, `extra training`, "
                                    "`extra task`, `gear`, `features`, `<feature> off|on`.")

    def _handle_status(self, ctx: RequestContext) -> OutgoingMessage:
        """
        Deliberately scoped to Penalty Engine only in this slice --
        TrustManager/GoalManager have no "list everything relevant"
        read API yet (both are designed around looking up a specific
        domain_id/goal_group_id, which this generic status command
        does not have). Adding one is a real future need, not invented
        here just to make this command feel more complete.
        """
        window = self.penalty_engine.get_active_or_frozen_penalty_window()
        if window is None:
            return OutgoingMessage(text="No active penalty window right now.")
        remaining = remaining_active_hours(window, ctx.now)
        target = target_active_hours(window)
        from visuals.style import bar
        return OutgoingMessage(
            text=(
                f"Penalty window: {window.status.value}\n"
                f"~{remaining:.1f}h remaining of {target:.1f}h target.\n"
                f"{bar(max(0.0, target - remaining), target)} served"          # owner, 2026-11-17: the same numbers as a bar
            ),
        )

    def _handle_preferences(self, ctx: RequestContext) -> OutgoingMessage:
        """
        Read-only. Only ever reachable once onboarding is complete
        (handle_message() routes an incomplete user through onboarding
        before this table is ever consulted) -- so `preferences` here
        is guaranteed to have language/ai_gender/identity_id all set,
        but this method re-checks rather than assuming, since a future
        caller of this handler shouldn't have to know that invariant to
        stay safe.
        """
        preferences, _was_created = self.onboarding_service.get_or_create_preferences(ctx.user.id, now=ctx.now)
        if not self.onboarding_service.is_complete(preferences):
            return OutgoingMessage(text="You haven't finished setup yet.")
        entry = get_identity(preferences.identity_id) if preferences.identity_id else None
        name = entry.display_name(preferences.language or "en") if entry else "(unknown)"
        return OutgoingMessage(
            text=(
                f"Language: {preferences.language}\n"
                f"AI voice: {preferences.ai_gender}\n"
                f"Personality: {name}"
            ),
        )

    # -------------------------------------------------------------------
    # Advanced Mode -- read/request/cancel/confirm
    # -------------------------------------------------------------------

    def _settle_mode_state(self, ctx: RequestContext) -> None:
        """Explicit application-layer orchestration, called at the start
        of every `mode ...` command -- never hidden inside a read.
        Settles Penalty Window state first (its own owner's job, via
        its own public API), then applies any deterministic,
        time/PW-driven mode-transition-request transitions. Both are
        writes, both are explicit here; `AdvancedMode`'s own read-only
        API (`get_current_mode`/`get_active_request`) never triggers
        either on its own -- see advanced_mode/README.md."""
        self.penalty_engine.ensure_current_state(ctx.now)
        self.advanced_mode_admin.advance_transition_state(self.penalty_engine, now=ctx.now)

    def _consent_id_for(self, ctx: RequestContext) -> str | None:
        """Builds a stable, per-message consent reference from the
        Discord message that triggered this call -- no general-purpose
        consent module or table; this is the smallest extension that
        gives `mode request ...` and `mode confirm` two independently
        auditable references, since they are necessarily two different
        incoming messages. `None` if this adapter call somehow has no
        message id available (handlers must check and respond safely,
        never construct a consent reference without one)."""
        if ctx.external_message_id is None:
            return None
        return f"discord_message:{ctx.external_message_id}"

    def _handle_mode_invalid(self, ctx: RequestContext) -> OutgoingMessage:
        """The 'mode' command-family invalid_handler -- catches
        anything starting with the token 'mode' that isn't one of the
        exact registered mode commands (e.g. 'mode nonsense',
        'mode request nonsense'). Deterministic, never falls through
        to Conversation Engine -- no fuzzy matching, just the family
        token check CommandRouter.route() itself performs."""
        return OutgoingMessage(
            text="That's not a recognized `mode` command. Try `mode`, `mode status`, "
                 "`mode request advanced`, `mode request standard`, `mode cancel`, or `mode confirm`."
        )

    def _handle_mode_status(self, ctx: RequestContext) -> OutgoingMessage:
        self._settle_mode_state(ctx)
        state = self.advanced_mode.get_current_mode()
        request = self.advanced_mode.get_active_request()

        lines = [
            f"Current mode: {state.current_mode.value}",
            f"Activated: {state.mode_activated_at.isoformat()}",
        ]
        if request is None:
            lines.append("No active mode transition request.")
        else:
            lines.append("")
            lines.append(f"Pending request: {request.source_mode.value} -> {request.target_mode.value}")
            lines.append(f"Status: {request.status.value}")
            lines.append(f"Requested: {request.requested_at.isoformat()}")
            if request.wait_started_at is not None:
                lines.append(f"Wait started: {request.wait_started_at.isoformat()}")
            if request.wait_interrupted_at is not None:
                lines.append(f"Wait interrupted: {request.wait_interrupted_at.isoformat()}")
            if request.confirmable_at is not None:
                lines.append(f"Confirmable at: {request.confirmable_at.isoformat()}")
            can_confirm = request.status == ModeTransitionStatus.AWAITING_CONFIRMATION
            lines.append(f"Can confirm now: {'yes' if can_confirm else 'no'}")
        return OutgoingMessage(text="\n".join(lines))

    def _handle_mode_request_advanced(self, ctx: RequestContext) -> OutgoingMessage:
        self._settle_mode_state(ctx)
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")

        state = self.advanced_mode.get_current_mode()
        if state.current_mode == OperatingMode.ADVANCED:
            return OutgoingMessage(text="You're already in Advanced Mode.")

        try:
            request = self.advanced_mode_admin.request_transition(
                self.penalty_engine, target_mode=OperatingMode.ADVANCED,
                requested_via_consent_id=consent_id, now=ctx.now,
            )
        except ActiveModeTransitionExistsError:
            return OutgoingMessage(
                text="You already have a pending mode transition request. Send `mode status` to "
                     "see it, or `mode cancel` to cancel it first."
            )

        lines = [
            f"Requested: {state.current_mode.value.capitalize()} -> Advanced.",
            "This requires a full, uninterrupted 24-hour wait, followed by a second, separate "
            "confirmation -- send `mode confirm` once eligible.",
        ]
        if request.status == ModeTransitionStatus.BLOCKED_BY_PENALTY_WINDOW:
            lines.append(
                "A Penalty Window is currently active or frozen -- the 24-hour wait will only "
                "start once it ends."
            )
        lines.append(
            "Note: most other Advanced Mode rules (delegated task authority, tokens, hygiene "
            "values, etc.) are not wired in yet -- only the mode itself changes for now."
        )
        return OutgoingMessage(text="\n".join(lines))

    def _handle_mode_request_standard(self, ctx: RequestContext) -> OutgoingMessage:
        self._settle_mode_state(ctx)
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")

        state = self.advanced_mode.get_current_mode()
        if state.current_mode == OperatingMode.STANDARD:
            return OutgoingMessage(text="You're already in Standard Mode.")
        if is_lowering(state.current_mode, OperatingMode.STANDARD):    # Advanced -> Standard lowers the difficulty: the Iron Contract
            refusal = self._iron_refusal(ctx)
            if refusal is not None:
                return refusal

        try:
            request = self.advanced_mode_admin.request_transition(
                self.penalty_engine, target_mode=OperatingMode.STANDARD,
                requested_via_consent_id=consent_id, now=ctx.now,
            )
        except ActiveModeTransitionExistsError:
            return OutgoingMessage(
                text="You already have a pending mode transition request. Send `mode status` to "
                     "see it, or `mode cancel` to cancel it first."
            )
        except MinimumTimeInAdvancedNotMetError:
            minimum_met_at = state.mode_activated_at + timedelta(days=30)
            return OutgoingMessage(
                text=f"You need at least 30 days in Advanced Mode before requesting Standard -- "
                     f"eligible from {minimum_met_at.isoformat()}."
            )

        lines = [
            f"Requested: {state.current_mode.value.capitalize()} -> Standard.",
            "This requires a full, uninterrupted 24-hour wait, followed by a second, separate "
            "confirmation -- send `mode confirm` once eligible.",
        ]
        if request.status == ModeTransitionStatus.BLOCKED_BY_PENALTY_WINDOW:
            lines.append(
                "A Penalty Window is currently active or frozen -- the 24-hour wait will only "
                "start once it ends."
            )
        return OutgoingMessage(text="\n".join(lines))

    @requires_unlocked()
    def _handle_mode_request_beginner(self, ctx: RequestContext) -> OutgoingMessage:
        """Owner, 2026-11-16: down to the beginner level; lowering the difficulty, so only while unlocked (the Iron Contract)."""
        self._settle_mode_state(ctx)
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")
        state = self.advanced_mode.get_current_mode()
        if state.current_mode == OperatingMode.BEGINNER:
            return OutgoingMessage(text="You're already in Beginner Mode.")
        try:
            request = self.advanced_mode_admin.request_transition(
                self.penalty_engine, target_mode=OperatingMode.BEGINNER, requested_via_consent_id=consent_id, now=ctx.now)
        except ActiveModeTransitionExistsError:
            return OutgoingMessage(text="You already have a pending mode transition request. Send `mode status` to see it, or `mode cancel` "
                                        "to cancel it first.")
        except MinimumTimeInAdvancedNotMetError:
            return OutgoingMessage(text=f"You need at least 30 days in Advanced Mode before going down -- eligible from "
                                        f"{(state.mode_activated_at + timedelta(days=30)).isoformat()}.")
        lines = [f"Requested: {state.current_mode.value.capitalize()} -> Beginner.",
                 "This requires a full, uninterrupted 24-hour wait, followed by a second, separate confirmation -- send `mode confirm` once eligible."]
        if request.status == ModeTransitionStatus.BLOCKED_BY_PENALTY_WINDOW:
            lines.append("A Penalty Window is currently active or frozen -- the 24-hour wait will only start once it ends.")
        return OutgoingMessage(text="\n".join(lines))

    def _handle_mode_cancel(self, ctx: RequestContext) -> OutgoingMessage:
        self._settle_mode_state(ctx)
        request = self.advanced_mode.get_active_request()
        if request is None:
            return OutgoingMessage(text="You don't have a pending mode transition request to cancel.")
        self.advanced_mode_admin.cancel_request(request.id, now=ctx.now)
        return OutgoingMessage(
            text=f"Cancelled your pending {request.source_mode.value} -> {request.target_mode.value} "
                 f"request. Your current mode is unchanged."
        )

    def _handle_mode_confirm(self, ctx: RequestContext) -> OutgoingMessage:
        self._settle_mode_state(ctx)
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")

        request = self.advanced_mode.get_active_request()
        if request is None:
            return OutgoingMessage(text="You don't have a pending mode transition request.")
        if is_lowering(request.source_mode, request.target_mode):   # lowering the difficulty: the Iron Contract (Phase G6)
            refusal = self._iron_refusal(ctx)
            if refusal is not None:
                return refusal

        if request.status != ModeTransitionStatus.AWAITING_CONFIRMATION:
            if request.status == ModeTransitionStatus.BLOCKED_BY_PENALTY_WINDOW:
                return OutgoingMessage(
                    text="Not yet -- a Penalty Window is still active or frozen. The 24-hour wait hasn't started."
                )
            if request.status == ModeTransitionStatus.PAUSED_BY_PENALTY_WINDOW:
                return OutgoingMessage(
                    text="Not yet -- a Penalty Window interrupted your wait. It will restart, from a "
                         "full 24 hours, once the Penalty Window ends."
                )
            if request.status == ModeTransitionStatus.WAITING:
                if request.confirmable_at is not None and request.confirmable_at > ctx.now:
                    hours = (request.confirmable_at - ctx.now).total_seconds() / 3600
                    return OutgoingMessage(
                        text=f"Not yet -- about {hours:.1f} more hour(s) of uninterrupted waiting "
                             f"needed. Send `mode status` to check anytime."
                    )
                return OutgoingMessage(text="Not yet -- still waiting. Send `mode status` to check.")
            return OutgoingMessage(text=f"Your request is currently {request.status.value} -- confirmation isn't available.")

        try:
            confirmed = self.advanced_mode_admin.confirm_transition(
                request.id, self.penalty_engine, confirmed_via_consent_id=consent_id, now=ctx.now,
            )
        except ModeTransitionInterruptedByPenaltyWindowError:
            return OutgoingMessage(
                text="A Penalty Window became active just before confirming -- your previous 24-hour "
                     "wait is no longer valid. It will restart, from a full 24 hours, once the "
                     "Penalty Window ends."
            )
        except ModeTransitionSourceModeMismatchError:
            return OutgoingMessage(
                text="Your mode changed by some other means before this could be confirmed -- this "
                     "request has been invalidated. Send a new `mode request ...` if you still want to switch."
            )
        except ModeTransitionNotConfirmableError:
            return OutgoingMessage(text="That request isn't ready to confirm right now. Send `mode status` to check.")

        return OutgoingMessage(text=f"Confirmed. Your mode is now: {confirmed.target_mode.value}.")

    # -------------------------------------------------------------------
    # Lock State commands (First Testable Keyholder Milestone, Slice C)
    # -------------------------------------------------------------------

    def _handle_lock_invalid(self, ctx: RequestContext) -> OutgoingMessage:
        """The 'lock' command-family invalid_handler -- same pattern as
        _handle_mode_invalid. Deterministic, never falls through to
        Conversation Engine."""
        return OutgoingMessage(
            text="I didn't catch that. Ask me what your lock status is, and you can update it with a button."
        )

    def _handle_lock_status(self, ctx: RequestContext) -> OutgoingMessage:
        if self.lock_read_by_keyholder:
            return self._lock_as_keyholder(ctx.now)               # D161: their lock is read in Chaster; nobody asks them what it is
        state = self.lock_state.get_current_knowledge_state(ctx.user.id)
        token = str(uuid4())                        # a fresh audit reference for each card; a press is a new report, made when it is pressed
        actions = (ActionSpec(action_id=f"lock_report:locked:{token}", label="I'm locked"), ActionSpec(action_id=f"lock_report:unlocked:{token}", label="I'm unlocked"))
        if state == LockKnowledgeState.UNKNOWN:
            return OutgoingMessage(text="You haven't told me your lock status yet.", actions=actions)
        if state == LockKnowledgeState.LOCKED_USER_REPORTED:
            return OutgoingMessage(text="Locked (as you reported).", actions=actions)
        return OutgoingMessage(text="Unlocked (as you reported).", actions=actions)

    def press(self, *, discord_user_id: str, action: str, ident: str) -> OutgoingMessage:
        """The `lock_report:<locked|unlocked>:<token>` buttons. The presser's own account decides who reported; the same write as the exact phrases."""
        if action not in ("locked", "unlocked") or self._clock is None:
            return OutgoingMessage(text="That isn't one of the options.")
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT user_account_id FROM user_channel_identities WHERE channel = 'discord' AND external_id = ?", (discord_user_id,))
        if row is None:
            return OutgoingMessage(text="This isn't yours to answer.")
        status = LockReportStatus.LOCKED_USER_REPORTED if action == "locked" else LockReportStatus.UNLOCKED_USER_REPORTED
        self.lock_state_admin.report_status(user_id=row["user_account_id"], status=status, reported_via_consent_id=f"discord_button:{ident}", now=self._clock.now())
        return OutgoingMessage(text=f"Recorded: you reported yourself as {action}.")

    def _handle_lock_report_locked(self, ctx: RequestContext) -> OutgoingMessage:
        return self._report_lock_status(ctx, status=LockReportStatus.LOCKED_USER_REPORTED)

    def _handle_lock_report_unlocked(self, ctx: RequestContext) -> OutgoingMessage:
        return self._report_lock_status(ctx, status=LockReportStatus.UNLOCKED_USER_REPORTED)

    def _report_lock_status(self, ctx: RequestContext, *, status: LockReportStatus) -> OutgoingMessage:
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")
        self.lock_state_admin.report_status(
            user_id=ctx.user.id, status=status, reported_via_consent_id=consent_id, now=ctx.now,
        )
        word = "locked" if status == LockReportStatus.LOCKED_USER_REPORTED else "unlocked"
        return OutgoingMessage(text=f"Recorded: you reported yourself as {word}.")

    # -------------------------------------------------------------------
    # Task Runtime commands (First Testable Keyholder Milestone, Slice C)
    # -------------------------------------------------------------------

    def _handle_task_invalid(self, ctx: RequestContext) -> OutgoingMessage:
        return OutgoingMessage(
            text="I didn't catch that. Ask me what your task is, or tell me if you'd like a new one (`task request`)."
        )

    def _handle_chaster_connect(self, ctx: RequestContext) -> OutgoingMessage:
        if self.lock_read_by_keyholder:
            return OutgoingMessage(text="You don't have to connect anything: you joined from your Chaster account, and I read your lock as its keyholder.")
        if self.chaster_oauth_client is None or self.chaster_connections is None:
            return OutgoingMessage(text="Chaster integration is not configured on this bot.")

        existing = self.chaster_connections.get(ctx.user.id)

        # Replaces (never accumulates) any earlier still-pending state
        # for this user -- the chaster_oauth_states table's own
        # UNIQUE(user_id) constraint enforces this at the database
        # level. An older, still-open authorization link becomes
        # immediately dead the moment this runs again.
        state = self.chaster_states.create_or_replace(user_id=ctx.user.id, now=ctx.now)
        url = self.chaster_oauth_client.build_authorization_url(state=state)
        # A user who is already connected (typically because the
        # connection expired or was revoked) is never blocked: they get
        # a fresh link. The existing connection is left untouched until
        # the callback succeeds and atomically replaces it, so an
        # abandoned link cannot destroy a working connection.
        intro = (
            f"You already have a Chaster connection (status: {existing.connection_status.value}). "
            f"Use this fresh link to re-link your account: {url}"
            if existing is not None else f"Connect your Chaster account: {url}"
        )
        return OutgoingMessage(
            text=f"{intro}\n\n"
                 f"This link is single-use and expires in 10 minutes. If you run `chaster connect` "
                 f"again before finishing, this link will stop working.\n\n{TERMS_NOTICE}"
        )

    def _chaster_chat_context(self, text: str, ctx: RequestContext) -> str | None:
        """Verified Chaster lock data for an ORDINARY conversation turn.

        Loaded when the message mentions anything lock-related
        (`mentions_lock_topic`) OR the user has an active Chaster
        connection. It is supporting context only: any problem (not
        connected, reconnect needed, outage, unexpected error) yields
        None and the chat simply continues without it -- context loading
        can never break or delay a reply beyond one bounded read-only
        call."""
        if self.chaster_token_manager is None:
            return None
        try:
            if not (self._chaster_connection_is_active(ctx.user.id) or mentions_lock_topic(text)):
                return None
            outcome = self._read_chaster_outcome(ctx)
        except Exception:
            logger.warning("Chaster chat context could not be loaded -- continuing without it", exc_info=True)
            return None
        if outcome is None or outcome.kind != ChasterToolOutcomeKind.LOCKS or not outcome.locks:
            return None          # live, 2026-11-30: "Active locks count: 0" (the keyholder account wears none) while the state block said locked
        return build_chaster_chat_context(outcome.locks, now=ctx.now)

    def _chaster_connection_is_active(self, user_id: str) -> bool:
        connections = self.chaster_connections
        if connections is None:
            return False
        connection = connections.get(user_id)
        return connection is not None and connection.connection_status == ConnectionStatus.ACTIVE

    def _answer_chaster_status_question(self, ctx: RequestContext) -> OutgoingMessage:
        """A natural-language lock-status question gets the same deterministic reply as `chaster status`: the verified data itself, with no model in between. A model used to
        phrase it, and in live use it garbled verified data ("I don't know the current state of your lock"), so a fact about the lock no longer passes through one. Not configured,
        not connected, reconnect required and outages all get their own fixed reply here too, so a model can never improvise manual commands for them."""
        if self.lock_read_by_keyholder:
            return self._lock_as_keyholder(ctx.now)
        outcome = self._read_chaster_outcome(ctx)
        if outcome is None:
            return self._handle_chaster_status(ctx)
        held = self._held_lock_message(outcome, ctx.now)
        if held is not None:
            return held
        return self._chaster_message(outcome.kind, now=ctx.now, detail=outcome.detail, locks=outcome.locks)

    def _lock_as_keyholder(self, now) -> OutgoingMessage:
        """D161: the lock of a wearer without a Chaster connection of their own, or plainly why it can't be shown."""
        held = self._held_lock_text()
        if held is not None:
            since = self._locked_for(now)
            return held if since is None else replace(held, text=f"{held.text} {since}", embed=replace(held.embed, description=f"{held.text} {since}"))
        return OutgoingMessage(text=("I can't see a lock of yours right now. If you wear one, I look again by myself every few minutes; "
                                                               "you don't have to connect anything."))

    def _locked_for(self, now) -> str | None:
        """"This lock has been on for 3 days." from Chaster's own start date; None when it isn't known."""
        try:
            days = self.held_lock_days(now) if self.held_lock_days is not None else None
        except Exception:
            logger.exception("How long the lock has run could not be read.")
            return None
        if days is None or days < 0:
            return None
        hours = int(days * 24)
        amount = f"{hours} hour{'s' if hours != 1 else ''}" if hours < 48 else f"{int(days)} days"
        return "It started less than an hour ago." if hours < 1 else f"It has been running for {amount}."

    def _held_lock_message(self, outcome, now) -> OutgoingMessage | None:
        """Bug fix 2026-11-16: the account connected here is the keyholder's, so it wears no lock; the owner's lock is read as its keyholder."""
        if outcome.kind != ChasterToolOutcomeKind.LOCKS or outcome.locks:
            return None
        return self._held_lock_text()

    def _held_lock_text(self) -> OutgoingMessage | None:
        if self.held_lock is None:
            return None
        try:
            obs = self.held_lock()
        except Exception:
            logger.exception("The keyholder's view of the lock could not be read.")
            return None
        if obs is None:
            return None
        status = getattr(obs.status, "value", str(obs.status))
        lines = [f"Your lock (held by your keyholder): **{status}**."]
        if status == "locked" and obs.is_frozen:
            lines.append("It is frozen by your keyholder: you stay locked until your keyholder releases you.")
        lines.append(f"Provider-reported by Chaster, read {self._clock_text(obs.fetched_at)}.")
        text = " ".join(lines)
        return OutgoingMessage(text=text, embed=EmbedSpec(title="\U0001f512 Chaster Status", description=text, color="blue"))

    def _clock_text(self, at) -> str:
        try:
            return self.held_lock_clock(at)
        except Exception:
            log_fallback(logger, "A time could not be written in the wearer's own zone; the raw time is shown.")
            return str(at)

    def _read_chaster_outcome(self, ctx: RequestContext) -> ChasterToolOutcome | None:
        """One read-only Chaster call through the self-healing token
        manager. None means Chaster is not configured on this bot."""
        if self.chaster_token_manager is None:
            return None
        try:
            locks = self.chaster_token_manager.call_with_token(
                ctx.user.id, now=ctx.now,
                operation=lambda token: self.chaster_lock_client.list_active_locks(access_token=token),
            )
        except ChasterNotConnectedError:
            return ChasterToolOutcome(kind=ChasterToolOutcomeKind.NOT_CONNECTED)
        except ChasterReauthorizationRequiredError:
            return ChasterToolOutcome(kind=ChasterToolOutcomeKind.RECONNECT_REQUIRED)
        except ChasterRefreshUnavailableError:
            return ChasterToolOutcome(kind=ChasterToolOutcomeKind.TEMPORARILY_UNAVAILABLE)
        except ChasterLockApiError as exc:
            return ChasterToolOutcome(kind=ChasterToolOutcomeKind.API_ERROR, detail=str(exc))
        return ChasterToolOutcome(kind=ChasterToolOutcomeKind.LOCKS, locks=tuple(locks))

    def _handle_chaster_status(self, ctx: RequestContext) -> OutgoingMessage:
        """Deterministic -- never reaches ConversationEngine. Read-only:
        makes exactly one real Chaster call (list_active_locks), never
        a write/unlock endpoint. `chaster_lock_id`/status/title values
        are the real, confirmed LockForWearer top-level fields (see
        docs/architecture/chaster_integration_technical_design.md's own
        diagnostic history) -- shown as-is, never interpreted beyond
        display (e.g. `status`'s raw string is shown directly, never
        mapped to any kind of pass/fail decision -- this handler only
        displays what Chaster reports, it never gates or decides
        anything from it)."""
        if self.lock_read_by_keyholder:
            return self._lock_as_keyholder(ctx.now)
        if self.chaster_token_manager is None:
            return OutgoingMessage(
                text="Chaster integration is not configured on this bot.",
                embed=EmbedSpec(
                    title="Chaster Not Configured",
                    description="Chaster integration is not configured on this bot.",
                    color="red",
                ),
            )

        outcome = self._read_chaster_outcome(ctx)
        assert outcome is not None  # guarded above
        held = self._held_lock_message(outcome, ctx.now)
        if held is not None:
            return held
        return self._chaster_message(outcome.kind, now=ctx.now, locks=outcome.locks, detail=outcome.detail)

    @staticmethod
    def _chaster_message(
        kind: ChasterToolOutcomeKind, *, now: datetime, locks: tuple[dict, ...] = (), detail: str | None = None,
    ) -> OutgoingMessage:
        """The single place Chaster state becomes a text + embed reply.
        Used by `chaster status` (the whole reply) and by the LLM tool
        path (only the embed is used there; the text is the model's)."""
        if kind == ChasterToolOutcomeKind.NOT_CONNECTED:
            return OutgoingMessage(
                text="Chaster Account Not Connected. Use `chaster connect` to link your account.",
                embed=EmbedSpec(
                    title="Chaster Account Not Connected",
                    description="Use `chaster connect` to link your Chaster account.",
                    color="red",
                ),
            )
        if kind == ChasterToolOutcomeKind.RECONNECT_REQUIRED:
            return OutgoingMessage(
                text="Chaster Reconnection Required. Your Chaster authorization has expired or was revoked. "
                     "Run `chaster connect` to get a fresh link.",
                embed=EmbedSpec(
                    title="Chaster Reconnection Required",
                    description="Your Chaster authorization has expired or was revoked and could not be "
                                "renewed automatically. Run `chaster connect` to get a fresh link.",
                    color="red",
                ),
            )
        if kind == ChasterToolOutcomeKind.TEMPORARILY_UNAVAILABLE:
            return OutgoingMessage(
                text="Chaster Temporarily Unavailable. Your connection is intact; please try again shortly.",
                embed=EmbedSpec(
                    title="Chaster Temporarily Unavailable",
                    description="Chaster could not be reached to renew your access. Your connection is "
                                "intact; please try again shortly.",
                    color="red",
                ),
            )
        if kind == ChasterToolOutcomeKind.API_ERROR:
            message = detail or "Chaster returned an error."
            return OutgoingMessage(
                text=f"Chaster API Error: {message}",
                embed=EmbedSpec(title="Chaster API Error", description=message, color="red"),
            )

        if not locks:
            return OutgoingMessage(
                text="You currently have no active locks.",
                embed=EmbedSpec(title="\U0001f512 Chaster Status", description="You currently have no active locks.", color="blue"),
            )
        fields = tuple(
            EmbedField(
                name=f"\U0001f512 {' '.join(lock_title(lock).split())[:200]}",   # a title is free text, and Discord refuses a field name over 256 characters
                value=f"**Status:** {lock_status_text(lock)}\n**Time Remaining:** {lock_time_remaining(lock, now=now)}",
            )
            for lock in locks
        )
        return OutgoingMessage(
            text=f"Active Locks ({len(locks)})",
            embed=EmbedSpec(title=f"\U0001f512 Active Locks ({len(locks)})", color="green", fields=fields),
        )

    def _embed_from_tool_outputs(self, tool_outputs: tuple, *, now: datetime) -> EmbedSpec | None:
        """Builds a deterministic embed from the REAL read-only tool
        output (never from model-written text), so a card can only show
        what Chaster actually reported. Only the first Chaster outcome
        is used; anything else yields no embed."""
        for output in tool_outputs:
            data = getattr(output, "data", None)
            if isinstance(data, ChasterToolOutcome):
                return self._chaster_message(data.kind, now=now, locks=data.locks, detail=data.detail).embed
        return None

    @staticmethod
    def _chaster_lock_title(lock: dict) -> str:
        return lock_title(lock)

    @staticmethod
    def _chaster_lock_status_text(lock: dict) -> str:
        return lock_status_text(lock)

    @staticmethod
    def _chaster_lock_time_remaining(lock: dict, *, now: datetime) -> str:
        return lock_time_remaining(lock, now=now)

    def _handle_chaster_disconnect(self, ctx: RequestContext) -> OutgoingMessage:
        """Deterministic local disconnect. Removes this bot's stored
        Chaster tokens and observation history for the user. It does
        NOT call Chaster: no token-revocation endpoint is confirmed to
        exist, so none is guessed at, and the reply says so plainly."""
        if self.chaster_connections is None:
            return OutgoingMessage(text="Chaster integration is not configured on this bot.")

        if not self.chaster_connections.delete(ctx.user.id):
            return OutgoingMessage(
                text="You have no Chaster connection to remove.",
                embed=EmbedSpec(
                    title="Nothing to Disconnect",
                    description="You have no Chaster connection. Use `chaster connect` to link your account.",
                    color="blue",
                ),
            )
        return OutgoingMessage(
            text="Chaster Disconnected. Your stored Chaster tokens were removed from this bot.",
            embed=EmbedSpec(
                title="Chaster Disconnected",
                description="Your stored Chaster tokens and fetched lock history were removed from this bot. "
                            "This does not notify Chaster. Use `chaster connect` to link again at any time.",
                color="green",
            ),
        )

    # Phase F2 -- Coaching Memory and Progressive Conditioning (the user's own control) ---------------------

    def _handle_memory(self, ctx: RequestContext) -> OutgoingMessage:
        if self._coaching_memory is None:
            return OutgoingMessage(text="Coaching Memory is not available on this bot.")
        entries = self._coaching_memory.entries(ctx.user.id)
        if not entries:
            return OutgoingMessage(text="Your Coaching Memory is empty.")
        lines = [f"`{e.short_id}` [{e.category}] {e.content}" for e in entries]
        return OutgoingMessage(text="Your Coaching Memory:\n" + "\n".join(lines)
                               + "\n\nErase one with `forget <id>` or everything with `forget all`.")

    def _handle_forget_all(self, ctx: RequestContext) -> OutgoingMessage:
        """Step one of two (Phase G6): a warning; `_confirm_pending_forget` erases on `yes`."""
        if self._coaching_memory is None and self._telemetry is None and self._research is None and self._coach is None:
            return OutgoingMessage(text="Coaching Memory is not available on this bot.")
        self._pending_forget[ctx.user.id] = ctx.now + FORGET_CONFIRM_WINDOW
        return OutgoingMessage(text=FORGET_ALL_WARNING)

    def _erase_everything(self, ctx: RequestContext) -> OutgoingMessage:
        parts = []
        if self._coaching_memory is not None:
            count = self._coaching_memory.forget_all(ctx.user.id)
            parts.append(f"Erased {count} entr{'y' if count == 1 else 'ies'}. Your Coaching Memory is empty.")
        if self._research is not None and self._research.revoke(ctx.user.id, now=ctx.now, reason="forget all"):
            parts.append("Research sharing is off, and the research server will be asked to erase everything sent under your pseudonym.")
        if self._telemetry is not None:
            erased = self._telemetry.forget_all(ctx.user.id)
            parts.append(f"Erased {erased} behavioral telemetry record{'' if erased == 1 else 's'}.")
        if self.explanations is not None and self.explanations.forget_words(ctx.user.id):
            parts.append("Your answers to my questions are erased; what was decided stays.")
        if self._coach is not None:
            erased = self._coach.forget_all(ctx.user.id)
            parts.append(f"Erased {erased} coach proposal{'' if erased == 1 else 's'} and commitment{'' if erased == 1 else 's'}. Your goals stay.")
        return OutgoingMessage(text=" ".join(parts))

    # Phase G6 -- the Iron Contract guard, the two-step `forget all` and vacations ------------------------------------------------------

    def _iron_refusal(self, ctx: RequestContext, *, always: bool = False) -> OutgoingMessage | None:
        if self._iron_contract is None:
            return None
        text = self._iron_contract.refusal(ctx.user.id, always=always)
        return None if text is None else OutgoingMessage(text=text)

    def _confirm_pending_forget(self, text: str, ctx: RequestContext) -> OutgoingMessage | None:
        """The second step of `forget all`: `yes` within FORGET_CONFIRM_WINDOW erases; any other message cancels the request (and is handled normally)."""
        expires = self._pending_forget.pop(ctx.user.id, None)
        if expires is None:
            return None
        if (text or "").strip().lower().rstrip(".!") == "yes" and ctx.now <= expires:
            return self._erase_everything(ctx)
        if (text or "").strip().lower().rstrip(".!") == "yes":
            return OutgoingMessage(text="That confirmation came too late; nothing was erased. Send `forget all` again if you still want it.")
        return None

    def _vacation_schedule(self, text: str, ctx: RequestContext) -> OutgoingMessage | None:
        """`vacation schedule <first day> <last day>` (YYYY-MM-DD, local dates, inclusive). Only while unlocked."""
        parts = (text or "").strip().split()
        if len(parts) < 2 or parts[0].lower() != "vacation" or parts[1].lower() != "schedule":
            return None
        if self._vacation is None:
            return OutgoingMessage(text="Vacations are not available on this bot.")
        if len(parts) != 4:
            return OutgoingMessage(text="Use `vacation schedule <first day> <last day>`, for example `vacation schedule 2026-12-24 2026-12-28`.")
        refusal = self._iron_refusal(ctx, always=True)
        if refusal is not None:
            return refusal
        try:
            start, end = date.fromisoformat(parts[2]), date.fromisoformat(parts[3])
        except ValueError:
            return OutgoingMessage(text="Dates must look like 2026-12-24.")
        outcome, vacation = self._vacation.schedule(ctx.user.id, start, end, now=ctx.now)
        texts = {
            "invalid": "The last day must not be before the first day.",
            "in_the_past": "A vacation cannot start in the past.",
            "too_long": f"A vacation can last at most {VACATION_MAX_DAYS} days.",
            "too_far_ahead": f"A vacation can start at most {VACATION_MAX_LEAD_DAYS} days ahead.",
            "already_planned": "You already have a vacation planned or running. Send `vacation` to see it.",
        }
        if vacation is None:
            return OutgoingMessage(text=texts.get(outcome.value, "That vacation could not be scheduled."))
        return OutgoingMessage(text=f"Vacation scheduled: {vacation.start_date.isoformat()} to {vacation.end_date.isoformat()}. "
                                    "During it no check-ins are sent and fully paused days are not evaluated; Progressive Conditioning does not rise. "
                                    "Penalties, tokens and your rules stay as they are. You can end it early at any time with `vacation end`.")

    def _handle_vacation_status(self, ctx: RequestContext) -> OutgoingMessage:
        if self._vacation is None:
            return OutgoingMessage(text="Vacations are not available on this bot.")
        v = self._vacation.current_or_next(ctx.user.id, ctx.now)
        if v is None:
            return OutgoingMessage(text="No vacation is planned. While you are unlocked you can schedule one with "
                                        "`vacation schedule <first day> <last day>` (at most "
                                        f"{VACATION_MAX_DAYS} days).")
        when = "running now" if v.running(ctx.now) else "planned"
        return OutgoingMessage(text=f"Vacation {when}: {v.start_date.isoformat()} to {v.end_date.isoformat()}. "
                                    + ("End it early with `vacation end`." if v.running(ctx.now) else "Cancel it with `vacation cancel` (only while unlocked)."))

    @requires_unlocked(always=True)
    def _handle_vacation_cancel(self, ctx: RequestContext) -> OutgoingMessage:
        if self._vacation is None:
            return OutgoingMessage(text="Vacations are not available on this bot.")
        if self._vacation.cancel_upcoming(ctx.user.id, now=ctx.now):
            return OutgoingMessage(text="Your planned vacation is cancelled.")
        return OutgoingMessage(text="There is no planned vacation that has not started. A running one can be ended with `vacation end`.")

    def _handle_vacation_end(self, ctx: RequestContext) -> OutgoingMessage:
        if self._vacation is None:
            return OutgoingMessage(text="Vacations are not available on this bot.")
        if self._vacation.end_now(ctx.user.id, now=ctx.now):
            return OutgoingMessage(text="Your vacation has ended. Everything runs normally again from now on.")
        return OutgoingMessage(text="No vacation is running right now.")

    def _handle_research_status(self, ctx: RequestContext) -> OutgoingMessage:
        if self._research is None:
            return OutgoingMessage(text="Research sharing is not available on this bot.")
        state = "on" if self._research.is_enabled(ctx.user.id) else "off"
        owner = "" if self._research.export_active else " The bot owner has not enabled the research export, so nothing is sent at the moment."
        return OutgoingMessage(text=f"Research sharing is {state} for you.{owner}\n{self._research.explanation}\nUse `research on` or `research off`.")

    def _handle_research_on(self, ctx: RequestContext) -> OutgoingMessage:
        if self._research is None:
            return OutgoingMessage(text="Research sharing is not available on this bot.")
        if not self._research.enable(ctx.user.id, now=ctx.now):
            return OutgoingMessage(text="Research sharing is already on.")
        owner = "" if self._research.export_active else " (The bot owner has not enabled the research export yet; nothing is sent until they do.)"
        return OutgoingMessage(text=f"Research sharing is on.{owner}\n{self._research.explanation}")

    def _handle_research_off(self, ctx: RequestContext) -> OutgoingMessage:
        if self._research is None:
            return OutgoingMessage(text="Research sharing is not available on this bot.")
        if not self._research.revoke(ctx.user.id, now=ctx.now):
            return OutgoingMessage(text="Research sharing is already off.")
        return OutgoingMessage(text="Research sharing is off. Nothing more is sent, and the research server will be asked to erase everything sent "
                                    "under your pseudonym.")

    def _handle_telemetry(self, ctx: RequestContext) -> OutgoingMessage:
        """Categories and counts only, never a metric value (the conditioning factor stays hidden, philosophy 4.2)."""
        if self._telemetry is None:
            return OutgoingMessage(text="Behavioral telemetry is not available on this bot.")
        summary = self._telemetry.summary(ctx.user.id)
        head = ("Behavioral telemetry is recorded for you: numeric facts derived from your check-ins, chat response times, token use and daily results, kept for 180 days "
                "and sent nowhere unless you turn on `research on`." if summary.recording else
                "Behavioral telemetry is not recorded for you (the invitation you accepted did not include it).")
        if not summary.counts:
            body = "There are no records."
        else:
            body = "Records: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in sorted(summary.counts.items()))
            body += f" (oldest {summary.oldest.date().isoformat()})." if summary.oldest else "."
        return OutgoingMessage(text=f"{head}\n{body}\nErase it with `forget all` (this also erases your Coaching Memory).")

    def _forget_one(self, text: str, ctx: RequestContext) -> OutgoingMessage | None:
        """`forget <id>` (the router only matches exact commands, so the argument is parsed here)."""
        parts = (text or "").strip().split()
        if len(parts) != 2 or parts[0].lower() != "forget" or parts[1].lower() == "all":
            return None
        if self._coaching_memory is None:
            return OutgoingMessage(text="Coaching Memory is not available on this bot.")
        if self._coaching_memory.forget(ctx.user.id, parts[1]):
            return OutgoingMessage(text="Erased.")
        return OutgoingMessage(text="No single entry matches that id. Use `memory` to see the ids.")

    def _handle_conditioning_status(self, ctx: RequestContext) -> OutgoingMessage:
        if self._conditioning is None:
            return OutgoingMessage(text="Progressive Conditioning is not available on this bot.")
        on = self._conditioning.is_enabled(ctx.user.id)
        return OutgoingMessage(text="Progressive Conditioning is " + ("on." if on else "off; it stays at its current level.")
                               + " Use `conditioning on` or `conditioning off`.")

    def _handle_conditioning_off(self, ctx: RequestContext) -> OutgoingMessage:
        if self._conditioning is None:
            return OutgoingMessage(text="Progressive Conditioning is not available on this bot.")
        return OutgoingMessage(text=self._wait_or(ctx, "conditioning"))

    def _wait_or(self, ctx: RequestContext, key: str) -> str:
        """G3 (owner, 2026-11-15): while locked a switch-off waits 24 hours and is then asked about; otherwise it applies now."""
        if getattr(self, "opt_outs", None) is not None:
            try:
                waiting = self.opt_outs.request_off(ctx.user.id, key, ctx.now)
            except Exception:
                logger.exception("The switch-off could not be deferred; it applies now.")
                waiting = None
            if waiting is not None:
                return waiting
        return self.apply_off(key, ctx.user.id, ctx.now)

    def _withdraw(self, ctx: RequestContext, key: str) -> None:
        if getattr(self, "opt_outs", None) is not None:
            try:
                self.opt_outs.withdraw(ctx.user.id, key, ctx.now)
            except Exception:
                logger.exception("A waiting switch-off could not be withdrawn.")

    def apply_off(self, key: str, user_id: str, now) -> str:
        """The switch-off itself (also called by opt_outs on the wearer's "Yes, switch it off")."""
        if key == "conditioning" and self._conditioning is not None:
            self._conditioning.set_enabled(user_id, False, now=now)
            return "Progressive Conditioning is off. It stays at its current level and will not increase."
        if key == "photo_check_ins" and self.photo_check_ins is not None:
            self.photo_check_ins.consent.set(user_id, False, now=now)
            return "Photo check-ins are off. An open one is closed and never counts as missed."
        if key == "proof_checks" and self.proof_switch is not None:
            return self.proof_switch(user_id, True, now)
        if key == "weekly_review" and self.weekly_review is not None:
            self.weekly_review.set(user_id, False, now=now)
            return "The weekly review is off. `weekly review on` starts it again."
        return "That isn't available on this bot."

    def _photo_switch(self, ctx: RequestContext):
        switch = self.photo_check_ins
        return switch if switch is not None and switch.user_id == ctx.user.id else None

    def _handle_photo_status(self, ctx: RequestContext) -> OutgoingMessage:
        switch = self._photo_switch(ctx)
        if switch is None:
            return OutgoingMessage(text=PHOTO_UNAVAILABLE)
        if switch.consent.is_on(ctx.user.id):
            return OutgoingMessage(text="Photo check-ins are on. `photo check-ins off` stops them.")
        return OutgoingMessage(text="Photo check-ins are off. `photo check-ins on` starts them.")

    def _handle_photo_on(self, ctx: RequestContext) -> OutgoingMessage:
        switch = self._photo_switch(ctx)
        if switch is None:
            return OutgoingMessage(text=PHOTO_UNAVAILABLE)
        switch.consent.set(ctx.user.id, True, now=ctx.now)
        self._withdraw(ctx, "photo_check_ins")
        return OutgoingMessage(text=PHOTO_ON)

    def _handle_photo_off(self, ctx: RequestContext) -> OutgoingMessage:
        switch = self._photo_switch(ctx)
        if switch is None:
            return OutgoingMessage(text=PHOTO_UNAVAILABLE)
        return OutgoingMessage(text=self._wait_or(ctx, "photo_check_ins"))

    def _weekly(self, ctx: RequestContext):
        review = self.weekly_review
        return review if review is not None and review.user_id == ctx.user.id else None

    def _handle_weekly_status(self, ctx: RequestContext) -> OutgoingMessage:
        review = self._weekly(ctx)
        if review is None:
            return OutgoingMessage(text=WEEKLY_UNAVAILABLE)
        if review.is_on(ctx.user.id):
            return OutgoingMessage(text="The weekly review is on: Sunday at 19:00, your week in plain numbers. `weekly review off` stops it.")
        return OutgoingMessage(text="The weekly review is off. `weekly review on` starts it again.")

    def _handle_weekly_on(self, ctx: RequestContext) -> OutgoingMessage:
        review = self._weekly(ctx)
        if review is None:
            return OutgoingMessage(text=WEEKLY_UNAVAILABLE)
        review.set(ctx.user.id, True, now=ctx.now)
        self._withdraw(ctx, "weekly_review")
        return OutgoingMessage(text="The weekly review is on: Sunday at 19:00, your week in plain numbers.")

    def _handle_weekly_off(self, ctx: RequestContext) -> OutgoingMessage:
        review = self._weekly(ctx)
        if review is None:
            return OutgoingMessage(text=WEEKLY_UNAVAILABLE)
        return OutgoingMessage(text=self._wait_or(ctx, "weekly_review"))

    def _handle_conditioning_on(self, ctx: RequestContext) -> OutgoingMessage:
        if self._conditioning is None:
            return OutgoingMessage(text="Progressive Conditioning is not available on this bot.")
        self._conditioning.set_enabled(ctx.user.id, True, now=ctx.now)
        self._withdraw(ctx, "conditioning")
        return OutgoingMessage(text="Progressive Conditioning is on again.")

    def _handle_channel_status(self, ctx: RequestContext) -> OutgoingMessage:
        if self._channel_service is None:
            return OutgoingMessage(text="Messages go to Discord. (Chaster chat is not available on this bot.)")
        return OutgoingMessage(text=f"Messages currently go to: {self._channel_service.current_channel(ctx.user.id).value}.")

    def _handle_channel_discord(self, ctx: RequestContext) -> OutgoingMessage:
        if self._channel_service is not None:
            self._channel_service.opt_out(ctx.user.id)
        return OutgoingMessage(text="Messages go to Discord.")

    def _handle_channel_chaster(self, ctx: RequestContext) -> OutgoingMessage:
        if self._channel_service is None:
            return OutgoingMessage(text="Chaster chat is not available on this bot.")
        from messaging.channel_service import OptInStatus
        status = self._channel_service.opt_in_chaster(ctx.user.id, ctx.now).status
        replies = {
            OptInStatus.ENABLED: "Done. I will now message you in your Chaster chat. Send `channel discord` here at any time to switch back.",
            OptInStatus.DISABLED_BY_OWNER: "Chaster chat is switched off on this bot.",
            OptInStatus.NOT_CONNECTED: "Connect your Chaster account first with `chaster connect`.",
            OptInStatus.BOT_NOT_READY: "Chaster chat is not set up on this bot yet.",
            OptInStatus.NO_CONVERSATION: "I could not find a Chaster chat with you. Send my Chaster account a message there first, then try again.",
            OptInStatus.UNAVAILABLE: "Chaster did not answer. Nothing was changed; try again later.",
        }
        return OutgoingMessage(text=replies[status])

    def _handle_channel_invalid(self, ctx: RequestContext) -> OutgoingMessage:
        return OutgoingMessage(text="Try `channel status`, `channel discord` or `channel chaster`.")

    def _handle_chaster_invalid(self, ctx: RequestContext) -> OutgoingMessage:
        return OutgoingMessage(
            text="That's not a recognized `chaster` command. Try `chaster connect`, `chaster status` or `chaster disconnect`."
        )

    def _present_title(self, title: str | None) -> str:
        """
        Deterministic Task Command Human-Readable Content: the exact
        same "never fabricate, render an explicit marker" convention
        Candidate B already established at the conversational
        prompt-rendering layer (conversation_engine/prompt_builder.py's
        own `_NOT_RECORDED`) -- reused here, not reinvented, so a
        legacy row with no recorded title reads identically whether
        the user sees it through free conversation or through a
        deterministic command reply.
        """
        return title if title is not None else "(not recorded)"

    def _task_open(self, user_id: str, now: datetime) -> bool:
        """D284: a task of today is still to be done. True when the records can't tell."""
        if self.todays_tasks is None:
            return True
        try:
            return any(t["state"].startswith(("planned", "still open", "offered", "in Chaster")) for t in self.todays_tasks(user_id, now))
        except Exception:
            logger.exception("Today's tasks could not be read for the reply check; a task counts as open.")
            return True

    def _handle_task_active(self, ctx: RequestContext) -> OutgoingMessage:
        # Live, 2026-11-30: "What is the obedience task today?" went to the model, which answered with tool jargon. Today's tasks come from the
        # records (obedience.get_obedience_today, wired by the bot), the same words the conversation is given.
        if self.todays_tasks is not None:
            try:
                tasks = self.todays_tasks(ctx.user.id, ctx.now)
            except Exception:
                logger.exception("Today's tasks could not be read for the task question.")
                tasks = None
            if tasks is not None:
                if not tasks:
                    # D219 (live, 2026-12-17): "What is my task today?" during a wear exemption got "the daily task comes at a moment in your
                    # free time", but no task is planned while one is in force (owner, 2026-11-14).
                    until = None
                    if self.exemption_until is not None:
                        try:
                            until = self.exemption_until(ctx.user.id, ctx.now)
                        except Exception:
                            logger.exception("The exemption could not be read for the task question.")
                    if until is not None:
                        return OutgoingMessage(text=f"No task today: there is no daily task while your wear exemption runs. It ends at {until}.")
                    return OutgoingMessage(text="Nothing assigned yet today. The daily task comes at a moment in your free time.")
                return OutgoingMessage(text="Today:\n" + "\n".join(f"- {t['kind'].split(' (')[0].capitalize()}: {t['task']} ({t['state'].split(':')[0]})"
                                                                for t in tasks))
        assignment = self.task_runtime.get_active_assignment(ctx.user.id)
        if assignment is None:
            return OutgoingMessage(text="No active task. Send `task request` to get one.")
        # Resolves the assignment's own exact pinned (template_id, template_version) --
        # never current_version -- same invariant ActiveTaskContextProvider already
        # enforces for the conversational path (task_catalog's own composite FK
        # guarantees this row exists; a None here would be a genuine, unexpected
        # inconsistency, not a normal state -- handled the same way a missing
        # title is: an explicit "(not recorded)" marker, never a crash).
        template = self.task_catalog.get_template(assignment.template_id, assignment.template_version)
        title = self._present_title(template.title if template is not None else None)
        return OutgoingMessage(
            text=f"Active: {title} ({assignment.template_id}, assigned {assignment.assigned_at.isoformat()})."
        )

    def _handle_task_request(self, ctx: RequestContext) -> OutgoingMessage:
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")

        existing = self.task_runtime.get_active_assignment(ctx.user.id)
        if existing is not None:
            existing_template = self.task_catalog.get_template(existing.template_id, existing.template_version)
            existing_title = self._present_title(existing_template.title if existing_template is not None else None)
            return OutgoingMessage(
                text=f"You already have an active task: {existing_title}. "
                     f"Send `task complete` or `task cancel` first."
            )

        lock_knowledge_state = self.lock_state.get_current_knowledge_state(ctx.user.id)
        eligible = self.task_runtime.get_eligible_templates(
            role=TaskInstanceRole.PRIMARY, operating_mode=self.advanced_mode.get_current_mode().current_mode.value,
            lock_knowledge_state=lock_knowledge_state,
        )
        chosen = select_eligible_template(eligible)
        if chosen is None:
            return OutgoingMessage(text="No eligible task available right now.")

        try:
            assignment = self.task_runtime_admin.assign_task(
                user_id=ctx.user.id, template_id=chosen.template_id, lock_knowledge_state=lock_knowledge_state,
                assigned_via_consent_id=consent_id, now=ctx.now,
            )
        except TaskNotEligibleError:
            return OutgoingMessage(text="That task is no longer eligible. Try `task request` again.")
        except TaskAssignmentConcurrencyError:
            return OutgoingMessage(text="You already have an active task. Send `task complete` or `task cancel` first.")
        except TaskAssignmentReferentialIntegrityError:
            return OutgoingMessage(text="Something went wrong assigning that task. It's been logged.")
        except TaskTemplateNotFoundForAssignmentError:
            return OutgoingMessage(text="That task is no longer available. Try `task request` again.")

        # `chosen` is the exact TaskTemplateVersion already selected for this
        # assignment -- reused directly, never a second lookup.
        return OutgoingMessage(text=f"Assigned: {self._present_title(chosen.title)}.")

    def _handle_task_complete(self, ctx: RequestContext) -> OutgoingMessage:
        return self._resolve_task(ctx, resolve=self.task_runtime_admin.complete_task, resolved_prefix="Completed")

    def _handle_task_cancel(self, ctx: RequestContext) -> OutgoingMessage:
        return self._resolve_task(ctx, resolve=self.task_runtime_admin.cancel_task, resolved_prefix="Cancelled")

    def _resolve_task(self, ctx: RequestContext, *, resolve, resolved_prefix: str) -> OutgoingMessage:
        consent_id = self._consent_id_for(ctx)
        if consent_id is None:
            return OutgoingMessage(text="Couldn't process that -- no stable message reference was available.")

        assignment = self.task_runtime.get_active_assignment(ctx.user.id)
        if assignment is None:
            return OutgoingMessage(text="No active task to resolve. Send `task request` to get one.")

        try:
            resolve(assignment_id=assignment.id, resolved_via_consent_id=consent_id, now=ctx.now)
        except TaskAssignmentTransitionError:
            return OutgoingMessage(text="That task isn't active anymore. Send `task active` to check.")
        except TaskAssignmentNotFoundError:
            return OutgoingMessage(text="Something went wrong resolving that task. It's been logged.")

        # Title-aware task complete/cancel confirmation: resolves the
        # assignment's own exact pinned (template_id, template_version) --
        # never current_version -- the same invariant `_handle_task_active`/
        # `_handle_task_request` already enforce. `assignment` was read
        # BEFORE resolve() transitioned it, so its own pinned version is
        # unaffected either way; the catalog lookup is independent of the
        # assignment's own status.
        template = self.task_catalog.get_template(assignment.template_id, assignment.template_version)
        title = self._present_title(template.title if template is not None else None)
        return OutgoingMessage(text=f"{resolved_prefix}: {title}.")
