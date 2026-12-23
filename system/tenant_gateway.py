"""
system/tenant_gateway.py

TenantGateway (v0.39 Phase E3): decides what ONE incoming Discord DM means when multi-wearer is on, and hands it to exactly one tenant.

Routing by the author's Discord id (tenancy.router):
  unknown / removed  -> a fixed refusal; the text is not processed and not stored anywhere.
  invited            -> only `accept` and `decline` mean something; anything else repeats the invitation. Nothing is stored.
  suspended          -> only the wearer's own safety commands (`halt`, `resume`, `leave`) work; everything else gets a fixed notice.
  active             -> the wearer's safety commands first, then the tenant's OWN ApplicationService (tenant zero: the existing one).

Wearer commands (exact, case-insensitive, handled before any conversation, never by a model):
  halt          stops every lock action for THIS tenant at once (its own execution halt, reason `wearer_halt`).
  resume        clears only a halt the wearer set; it cannot clear the keyholder's halt or a new tenant's initial halt.
  leave         asks for confirmation; `leave confirm` ends the membership unilaterally and immediately: the tenant is removed, its
                execution is halted and its loop stops.
  accept/decline (invited only) record or refuse consent. Acceptance writes a consent record into the tenant's own database.

  timezone / holidays  (active additional wearer) show or set their own IANA time zone and public-holiday country (system.wearer_locale).

Owner command (only from tenant zero's Discord id, i.e. the owner's verified identity): `invite <discord id> <name>`.

Logging: a message is stored only in the database of the tenant it belongs to; strangers' and invitees' texts are never stored.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from application.models import EmbedSpec, IncomingMessage, OutgoingMessage
from behavioral_telemetry.store import TELEMETRY_DISCLOSURE
from iron_contract.guard import IRON_CONTRACT_DISCLOSURE
from messaging.keyholder_inbox import invitation_answer
from chaster_execution.control import ExecutionControl
from database.database import Database
from database.models import ConsentAction, ConsentRecord, ConsentTargetType
from infrastructure.clock import Clock
from infrastructure.database import Database as CoreDatabase
from system.discord_move import TEXTS as MOVE_TEXTS, asks_for_discord, code_in, directions
from system.tenant_loops import TenantLoopSupervisor
from system.wearer_locale import WearerLocaleStore, normalize_country, valid_timezone
from system.wearer_settings import apply_settings
from system.wearer_settings_text import split_settings
from tenancy.admin import AdminOutcome, TenantAdmin
from tenancy.models import WEARER_HALT_REASON, Tenant
from tenancy.registry import TenantRegistry, resolve_db_path
from tenancy.router import RouteKind, TenantRouter

from infrastructure.decision_log import about_wearer, decision
from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.system.tenant_gateway")

__all__ = ["TenantGateway", "GatewayReply", "InvitationNotifier", "WEARER_HALT_REASON", "TEXTS", "invitation_text", "invitation_shown", "INVITED_REMINDER"]

CONSENT_TARGET = "multi_wearer_keyholder"

# Owner, 2026-11-28: the experience level at onboarding (the beginner profile decided by Claude).
EXPERIENCE_ASK = ("You start at the Beginner level (gentler numbers). Real lock experience? Send `experience experienced` within your first week "
                  "to start at Standard.")         # D247: shorter

TEXTS = {
    "stranger": "This bot only talks with people its keyholder has invited.",
    "experience_ask": EXPERIENCE_ASK,
    "experience_set": "Noted: you start at Standard. Advanced stays a separate request later (`mode request advanced`).",
    "experience_beginner": "Noted: you stay at the Beginner level. It moves on by itself as you go.",
    "experience_late": "Your starting level is already settled; levels change through `mode request ...` now.",
    "accepted": ("Welcome, you're in! First your time zone (`timezone Europe/Berlin`) and public holidays (`holidays DE` or `holidays none`), "
                 "then any message to set up. `halt` stops every lock action at once, `leave` ends your membership.\n" + EXPERIENCE_ASK),
    "accept_failed": "That did not work, nothing was changed. Please try again.",
    "declined": "You declined the invitation. Nothing about you is kept as an active membership.",
    "suspended": "Your keyholder has paused your membership for now. `halt` and `leave` still work at any time.",
    "halted": ("Done: every lock action for you is stopped. While it stays on I can't open your lock either (hygiene, exemptions, releases); "
               "Chaster's own emergency unlock still works. Send `resume` to undo your own halt."),
    "halt_failed": "The halt could not be written. Please try again at once; if it keeps failing, use Chaster directly.",
    "resumed": "Your own halt is cleared.",
    "resume_refused": "There is no halt of yours to clear. A halt set by your keyholder can only be cleared by them.",
    "leave_confirm": ("Leaving ends your membership at once: your lock is no longer managed by this bot. "
                      "Send `leave confirm` to leave."),
    "left": "You have left. Your lock is no longer managed by this bot. Nothing more will happen on your behalf.",
    "left_locked": " It stays locked in Chaster until your keyholder releases it there; I've told them. Chaster's own emergency unlock works at any time.",
    "owner_cannot_leave": "The owner's own account cannot leave.",
    "unavailable": "I cannot reach your space right now. Your safety commands `halt` and `leave` still work.",
    "invite_usage": "Usage: `invite <discord id> <name>`.",
    "no_lock": "No lock is connected with you right now. Once this keyholder holds your lock it gets connected; if I need anything from you, I ask.",
    "lock_unreachable": "I cannot check Chaster right now. Nothing was changed; try again later.",
    "lock_not_managed": "The paired lock is not currently a locked lock held by this bot, so nothing can act on it.",
    "lock_confirmed": "Confirmed. This lock is now yours to be managed here; `halt` still stops everything at once.",
    "lock_rejected": "The pairing was removed. Nothing will act on that lock.",
    "nothing_to_confirm": "There is nothing to confirm.",
    "locale_owner": "The owner's time zone and public holidays come from APP_TIMEZONE and HOLIDAY_COUNTRY in the configuration.",
    "timezone_show": "Your time zone: {}. Change it with `timezone <name>`, for example `timezone Europe/Berlin`.",
    "timezone_invalid": "That is not a time zone I know. Use a region name such as `Europe/Berlin` or `America/New_York`, or `UTC`.",
    "timezone_guessed": "Wrong one? Just tell me your city.",
    "timezone_set": "Your time zone is now {}. Quiet hours, check-ins, your day and the release windows follow it from now on.",
    "holidays_show": "Your public holidays: {}. Change them with `holidays <country code>` (for example `holidays DE`) or `holidays none`.",
    "holidays_invalid": "I do not know that country code. Use a two-letter code such as `DE` or `US`, or `none`.",
    "holidays_set": "Your public holidays are now: {}. They count as free days from now on.",
}

_INVITE_TEXTS = {
    AdminOutcome.DONE: "Invitation created; the person will get a DM and must send `accept` themselves.",
    AdminOutcome.CAP_REACHED: "Refused: the tenant cap is reached.",
    AdminOutcome.REFUSED: "Refused: that Discord id already belongs to a tenant.",
    AdminOutcome.INVALID: "Refused: a Discord id is 5-25 digits and a name 1-64 characters.",
    AdminOutcome.NOT_OWNER: "Refused: only the owner can invite.",
    AdminOutcome.OWNER_NOT_CONFIGURED: "Refused: OWNER_USER_ID is not configured.",
}


# Roadmap slice 8 (work queue Q9, owner 2026-11-13): the invitation discloses the coach and the spot checks, which are on by default and can be
# switched off at any time.
COACH_DISCLOSURE = ("A coach proposes goals and commitments; they start only on your own button. Now and then a Done report is spot-checked "
                    "with a Chaster photo task judged by the Chaster community; a failed or missed check is asked about first. `proof checks off` "
                    "stops the spot checks at any time.")


# Owner, 2026-11-16: what he told the first tester; the invitation they accept must say the same.
OPERATOR_DISCLOSURE = ("Your records (messages, check-ins, tasks, your lock's data) are stored on the computer of the keyholder who invited you; "
                       "as the operator they can see them and use them to improve the system. You start at the beginner level with the extras "
                       "(erotic tasks, workouts, temptations, protocol) off; `features` shows them and `<feature> on` starts one.")


# D282 (owner, 2026-12-23): only people who want to test for a long time; leaving stays possible at any time.
LONG_TERM = ("- This is a long-term test: please join only if you'd like to stay for a long time. That means relocking after each release, not one long "
             "lock. You can still leave whenever you want.\n")
D282_AT = datetime(2026, 12, 23, 11, 20, tzinfo=timezone.utc)       # invitations sent before this did not say it


def invitation_text(name: str, *, long_term: bool = True) -> str:
    """D247 (owner, 2026-12-20: "I thought it was a lot. Could that be abridged?"): the same facts in short lines. It is the consent the wearer
    accepts, so every disclosure stays (tests pin each phrase), and the markers the consent checks read ("behavioral telemetry", "Iron
    Contract") stay in it."""
    from behavioral_telemetry.store import DISCLOSURE_MARKER, RETENTION_DAYS
    from iron_contract.guard import IRON_CONTRACT_MARKER
    return (f"Hello {name}! The keyholder of this bot invited you to let it be the keyholder for your Chaster lock. In short:\n"
            "- It may lock and release your lock within its safety rules. `halt` stops every lock action at once, `leave` ends everything.\n"
            "- Your records stay on your keyholder's computer; as the operator they can see them and use them to improve the system.\n"
            "- Progressive Conditioning: earning a release gets gradually harder; the exact amount stays hidden. `conditioning off` keeps it at its "
            "current level.\n"
            "- Coaching Memory keeps your goals, patterns and quotes (`memory` shows it, `forget` erases it); the bot may write private suggestions "
            "about your regime to your keyholder.\n"
            f"- Your keyholder gets {DISCLOSURE_MARKER} (chat response times, token use, daily results), kept {RETENTION_DAYS} days: `telemetry` "
            "shows it, `forget all` erases it, and nothing is sent anywhere unless you separately opt in.\n"
            f"- {IRON_CONTRACT_MARKER}: While you are locked you can't switch back to Standard Mode or schedule or cancel a vacation, and the coach "
            "will not negotiate deadlines or excuses. Your health, safety and real emergencies always come first, and `halt`, `leave`, "
            "`conditioning off`, `research off` and `forget all` always work.\n"
            "- A coach proposes goals; they start only on your own button. Some Done reports are spot-checked with a Chaster photo task; "
            "`proof checks off` stops that.\n"
            "- You start at the beginner level with the extras (erotic tasks, workouts, temptations, protocol) off; `features` shows them.\n"
            + (LONG_TERM if long_term else "") +
            "Reply `accept` to join or `decline` to refuse. Nothing happens until you accept.")


def _invitation_v1(name: str) -> str:
    """The invitation as worded until D247: the consent recorded for anyone invited before then is the text they actually saw."""
    return (f"Hello {name}. The keyholder of this bot has invited you to let it act as a keyholder for your Chaster lock.\n"
            "If you accept: the bot keeps your own separate records (goals, check-ins, trust) and may lock or release your managed lock "
            "within its safety rules. You can stop every lock action at any moment with `halt`, and end everything with `leave`.\n"
            "This system uses Progressive Conditioning: over time, earning a release becomes gradually harder. The exact amount stays hidden. "
            "The bot also keeps a Coaching Memory of your goals, patterns and quotes, which you can view with `memory` and erase with `forget`, "
            "and it may write private suggestions about your regime for your keyholder. You can switch Progressive Conditioning off at any time "
            "with `conditioning off`; it then stays at its current level. " + COACH_DISCLOSURE + " " + TELEMETRY_DISCLOSURE + " "
            + IRON_CONTRACT_DISCLOSURE + " " + OPERATOR_DISCLOSURE + "\n"
            "Reply `accept` to join or `decline` to refuse. Nothing happens until you accept.")


D247_AT = datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)      # invitations sent before this showed the long wording
INVITED_REMINDER = ("Reply `accept` to join or `decline` to refuse. Nothing happens until you accept. Send `invitation` to read it again.")


def invitation_shown(tenant) -> str:
    """D247: the invitation this person was actually shown (the long wording for anyone invited before D247_AT,
    without the long-term line before D282_AT)."""
    invited = getattr(tenant, "invited_at", None)
    if invited is not None and invited.tzinfo is not None and invited < D247_AT:
        return _invitation_v1(tenant.display_name)
    before = invited is not None and invited.tzinfo is not None and invited < D282_AT
    return invitation_text(tenant.display_name, long_term=not before)


@dataclass(frozen=True)
class GatewayReply:
    text: str
    embed: EmbedSpec | None = None
    log_db: Database | None = None          # where this exchange may be stored (None: not stored at all)
    from_model: bool = False                # the conversation model wrote it (memory_seed restores only those)
    # Owner, 2026-11-14: with multi-wearer on, every DM (the owner's too) comes through here, and buttons and follow-up cards were dropped.
    actions: tuple = ()
    followups: tuple = ()
    wearer: str | None = None               # D155: the additional wearer's tenant id, for the log lines (None: the owner, or nobody's)
    held: bool = False                      # D189: answered together with their next message; nothing is sent


def _reply(outgoing: OutgoingMessage, log_db) -> GatewayReply:
    return GatewayReply(outgoing.text, outgoing.embed, log_db, getattr(outgoing, "from_model", False),
                        tuple(getattr(outgoing, "actions", ()) or ()), tuple(getattr(outgoing, "followups", ()) or ()),
                        held=bool(getattr(outgoing, "held", False)))


class TenantGateway:
    def __init__(self, *, registry: TenantRegistry, supervisor: TenantLoopSupervisor, admin: TenantAdmin | None,
                 owner_user_id: str | None, tenant_zero_handler: Callable[[IncomingMessage], OutgoingMessage],
                 tenant_zero_db: Database, tenant_dir, clock: Clock, tenant_zero_control: ExecutionControl | None = None,
                 pairing=None) -> None:
        self._registry = registry
        self._router = TenantRouter(registry)
        self._supervisor = supervisor
        self._admin = admin
        self._owner = owner_user_id
        self._zero_handler = tenant_zero_handler
        self._zero_db = tenant_zero_db
        self._zero_control = tenant_zero_control or ExecutionControl(tenant_zero_db.db_path, core=tenant_zero_db._core)
        self._tenant_dir = tenant_dir
        self._pairing = pairing          # system.lock_pairing.LockPairingService (Phase E4)
        # D159: `(key, text)` -> the owner's notification queue. A wearer who leaves or disconnects a lock the bot froze can't open it themselves,
        # so the person with the keyholder account is told to release it by hand.
        self.notify_owner: Callable[[str, str], None] | None = None
        self._clock = clock
        self.discord_app_id: Callable[[], str | None] = lambda: None          # D275
        self._wrong_codes: dict[str, list[datetime]] = {}

    async def handle(self, incoming: IncomingMessage) -> GatewayReply:
        route = self._router.route_discord(incoming.external_user_id)
        wearer = None if route.tenant is None or route.tenant.is_tenant_zero else route.tenant.id
        with about_wearer(wearer):
            return replace(await self._handle(incoming, route), wearer=wearer)

    async def _handle(self, incoming: IncomingMessage, route) -> GatewayReply:
        command = (incoming.text or "").strip().lower()
        if route.kind is RouteKind.UNKNOWN:
            code = code_in(incoming.text)
            if code is not None:
                return await self._move_to_discord(code, incoming)
            return GatewayReply(TEXTS["stranger"])
        tenant = route.tenant
        if route.kind is RouteKind.INVITED:
            return await self._invited(tenant, command, incoming)

        log_db = await self._log_db(tenant)
        safety = await self._safety_command(tenant, command)
        if safety is not None:
            return GatewayReply(safety, log_db=log_db)
        if route.kind is RouteKind.SUSPENDED:
            return GatewayReply(TEXTS["suspended"], log_db=log_db)
        locale = await self._locale_command(tenant, incoming.text or "")
        if locale is not None:
            return GatewayReply(locale, log_db=log_db)
        experience = await self._experience_command(tenant, command)
        if experience is not None:
            return GatewayReply(experience, log_db=log_db)
        if not tenant.is_tenant_zero and command in ("lock", "confirm lock", "reject lock"):
            return GatewayReply(await asyncio.to_thread(self._lock_command, tenant, command), log_db=log_db)
        done = await self._settings(tenant, incoming.text or "")
        if done is not None:
            said, rest = done
            if not rest and not incoming.images:
                return GatewayReply(said, log_db=log_db)
            answer = await self._to_runtime(tenant, replace(incoming, text=rest), log_db)
            if answer.held:                                                  # D189: the rest is answered with their next message
                return GatewayReply(said, log_db=log_db)
            return replace(answer, text=f"{said}\n\n{answer.text}")

        if tenant.is_tenant_zero:
            owner = self._owner_command(incoming.text or "")
            if owner is not None:
                return GatewayReply(owner, log_db=log_db)
            outgoing = await asyncio.to_thread(self._zero_handler, incoming)
            return _reply(outgoing, log_db)
        return await self._to_runtime(tenant, incoming, log_db)

    async def _to_runtime(self, tenant: Tenant, incoming: IncomingMessage, log_db) -> GatewayReply:
        runtime = await self._supervisor.get_or_build(tenant.id)
        if runtime is None:
            return GatewayReply(TEXTS["unavailable"], log_db=log_db)
        if runtime.tenant_id != tenant.id:                                   # hardening: never hand a message to another tenant's runtime
            logger.error("Runtime mismatch for a routed message; refused.")
            return GatewayReply(TEXTS["unavailable"])
        outgoing = await asyncio.to_thread(runtime.handle_message, incoming)
        return _reply(outgoing, log_db)

    # ------------------------------------------------------------------ D275: a Chaster wearer continues on Discord

    async def _move_to_discord(self, code: str, incoming: IncomingMessage) -> GatewayReply:
        now, sender = self._clock.now(), incoming.external_user_id
        tries = [t for t in self._wrong_codes.get(sender, []) if now - t < timedelta(hours=1)]
        if len(tries) >= 5:
            return GatewayReply(TEXTS["stranger"])
        tenant = self._registry.move_to_discord(code=code, discord_id=sender, now=now)
        if tenant is None:
            self._wrong_codes[sender] = [*tries, now]
            decision("join", "Someone sent a code for moving to Discord that is not valid.")
            return GatewayReply(MOVE_TEXTS["wrong"])
        decision("join", "A wearer who joined over Chaster continues on Discord.", tenant=tenant.id)
        await self._supervisor.stop_tenant(tenant.id)                        # rebuilt with their Discord account and their new route
        if await self._supervisor.get_or_build(tenant.id) is None:
            logger.error("Tenant %s: could not be started right after moving to Discord; the loop tries again.", tenant.id)
        return GatewayReply(MOVE_TEXTS["moved"], log_db=await self._log_db(tenant))

    # ------------------------------------------------------------------ invited

    async def _invited(self, tenant: Tenant, command: str, incoming: IncomingMessage) -> GatewayReply:
        now = self._clock.now()
        decision("join", "An invited person answered on Discord.", name=tenant.display_name,
                 taken_as=command if command in ("accept", "decline") else "something else: the invitation is sent again")
        if command == "accept":
            accepted = self._registry.accept(discord_id=incoming.external_user_id, now=now)
            if accepted is None:
                return GatewayReply(TEXTS["accept_failed"])
            runtime = await self._supervisor.get_or_build(accepted.id)
            if runtime is not None:
                self._record_consent(Database(runtime.db_path, core=runtime.core), now, invitation_shown(tenant))
            return GatewayReply(TEXTS["accepted"])
        if command == "decline":
            self._registry.leave(discord_id=incoming.external_user_id, now=now)
            return GatewayReply(TEXTS["declined"])
        # D247 (owner, 2026-12-20: "This part was already sent, so PLEASE don't send it again"): only on request.
        return GatewayReply(invitation_shown(tenant) if command == "invitation" else INVITED_REMINDER)

    async def chaster_command(self, tenant_id: str, text: str) -> str | tuple[str, str] | None:
        """Owner, 2026-11-28: a wearer on Chaster has the same gateway commands as on Discord: `halt`, `resume`, `leave`, `timezone`,
        `holidays`, `lock` / `confirm lock` / `reject lock` and `experience`. None when the message is none of them (their runtime answers it); (answer, rest)
        when only a part of it was (D157): the runtime answers the rest."""
        tenant = self._registry.get(tenant_id)
        if tenant is None or tenant.is_tenant_zero:
            return None
        with about_wearer(tenant_id):
            return await self._chaster_command(tenant, text)

    async def _chaster_command(self, tenant: Tenant, text: str) -> str | tuple[str, str] | None:
        command = (text or "").strip().lower()
        safety = await self._safety_command(tenant, command)
        if safety is not None:
            return safety
        if tenant.status.value == "suspended":
            return TEXTS["suspended"]
        locale = await self._locale_command(tenant, text or "")
        if locale is not None:
            return locale
        if command in ("lock", "confirm lock", "reject lock"):
            return await asyncio.to_thread(self._lock_command, tenant, command)
        experience = await self._experience_command(tenant, command)
        if experience is not None:
            return experience
        if not tenant.discord_id and asks_for_discord(text):
            return directions(self._registry, tenant.id, app_id=self.discord_app_id(), now=self._clock.now())
        done = await self._settings(tenant, text or "")
        return done if done is None or done[1] else done[0]

    async def _settings(self, tenant: Tenant, text: str) -> tuple[str, str] | None:
        """D157 (live, 2026-12-10): a wearer's settings in plain words and several at once, also before onboarding is done (it took the whole
        message for an answer and dropped the limits in it). (what was saved, the rest of the message), or None when there are none."""
        if tenant.is_tenant_zero:
            return None
        found, rest = split_settings(text)
        guessed = None
        if not found and 0 < len(text.split()) <= 3:
            runtime = await self._supervisor.get_or_build(tenant.id)
            if runtime is not None and runtime.tenant_id == tenant.id:
                from system.wearer_settings_text import Setting as _Setting, bare_timezone
                locale = await asyncio.to_thread(lambda: WearerLocaleStore(runtime.core).get())
                if locale.timezone is None and (guessed := bare_timezone(text, locale.holiday_country)) is not None:
                    found, rest = [_Setting("timezone", guessed)], ""
        if not found:
            return None
        runtime = await self._supervisor.get_or_build(tenant.id)
        if runtime is None or runtime.tenant_id != tenant.id:
            return TEXTS["unavailable"], ""
        replies, left = await asyncio.to_thread(apply_settings, runtime.core, runtime.wearer_user_id, found, self._clock.now(),
                                                custom=getattr(runtime, "custom_tasks", None), kinks=getattr(runtime, "kinks", None))
        if not replies:
            return None
        rest = "\n".join([rest, *left]).strip()
        if any(f.kind in ("timezone", "holidays") for f in found):
            await self._supervisor.stop_tenant(tenant.id)
        if guessed is not None:
            replies.append(TEXTS["timezone_guessed"])
        return "\n\n".join(replies), rest

    async def _experience_command(self, tenant: Tenant, command: str) -> str | None:
        """The experience level at onboarding (owner 2026-11-28: the beginner profile decided by Claude). Within the first week only."""
        parts = command.split()
        if not parts or parts[0] != "experience" or tenant.is_tenant_zero:
            return None
        if len(parts) == 1:
            return TEXTS["experience_ask"]
        if tenant.accepted_at is None or (self._clock.now() - tenant.accepted_at).days >= 7:
            return TEXTS["experience_late"]
        if parts[1] in ("beginner", "new"):
            return TEXTS["experience_beginner"]
        if parts[1] not in ("experienced", "standard"):
            return TEXTS["experience_ask"]
        runtime = await self._supervisor.get_or_build(tenant.id)
        if runtime is None or runtime.tenant_id != tenant.id:
            return TEXTS["unavailable"]
        from advanced_mode.repository import AdvancedModeAdministration
        moved = AdvancedModeAdministration(runtime.db_path, core=runtime.core).start_experienced_wearer_at_standard(now=self._clock.now())
        return TEXTS["experience_set"] if moved else TEXTS["experience_late"]

    async def chaster_invited(self, account: str, text: str) -> str:
        """Owner, 2026-11-28: an invited wearer answers over Chaster. `accept` starts their own space (Chaster is their channel), `decline`
        ends the invitation; anything else gets the invitation again."""
        tenant = self._registry.find_by_chaster_account(account)
        if tenant is None or tenant.status.value != "invited":
            return ""
        command = invitation_answer(text)
        # D155: what they wrote is not kept before they accept, only what it was taken for.
        decision("join", "An invited person answered over Chaster.", tenant=tenant.id, name=tenant.display_name,
                 taken_as=command or "something else: a short reminder (D247)")
        now = self._clock.now()
        if command == "accept":
            accepted = self._registry.accept_chaster(chaster_account_id=account, now=now)
            if accepted is None:
                logger.warning("The acceptance of %s over Chaster could not be recorded.", tenant.id)
                return TEXTS["accept_failed"]
            runtime = await self._supervisor.get_or_build(accepted.id)
            decision("join", "They joined over Chaster.", tenant=accepted.id, started=runtime is not None)
            if runtime is not None:
                self._record_consent(Database(runtime.db_path, core=runtime.core), now, invitation_shown(tenant))
            return TEXTS["accepted"]
        if command == "decline":
            self._registry.leave_chaster(chaster_account_id=account, now=now)
            return TEXTS["declined"]
        asked = (text or "").strip().lower().strip("`'\"\u201c\u201d.!? \n") == "invitation"
        return invitation_shown(tenant) if asked else INVITED_REMINDER        # D247: never the whole text again unasked

    def _record_consent(self, db: Database, now: datetime, shown: str) -> None:
        try:
            db.save_consent_record(ConsentRecord(
                created_at=now, target_type=ConsentTargetType.INTEGRATION, target_id=CONSENT_TARGET,
                action=ConsentAction.APPROVED, explanation_shown=shown, user_comment="accept"))
        except Exception:
            logger.exception("Recording the acceptance in the tenant database failed; the registry still holds the acceptance time.")

    # ------------------------------------------------------------------ wearer safety commands

    async def _safety_command(self, tenant: Tenant, command: str) -> str | None:
        if command == "halt":
            return self._halt(tenant)
        if command == "resume":
            return self._resume(tenant)
        if command == "leave":
            return TEXTS["owner_cannot_leave"] if tenant.is_tenant_zero else TEXTS["leave_confirm"]
        if command == "leave confirm":
            if tenant.is_tenant_zero:
                return TEXTS["owner_cannot_leave"]
            return await self._leave(tenant)
        return None

    def _tenant_core(self, tenant: Tenant):
        """(path, core) of an EXISTING tenant database, or None when it was never created (then nothing can act for the tenant)."""
        runtime = self._supervisor.runtimes.get(tenant.id)
        if runtime is not None:
            return runtime.db_path, runtime.core
        if tenant.archived_at is not None:
            return None
        path = resolve_db_path(tenant, self._tenant_dir)
        return (path, CoreDatabase(path)) if path.exists() else None

    def _control(self, tenant: Tenant) -> ExecutionControl | None:
        if tenant.is_tenant_zero:
            return self._zero_control
        found = self._tenant_core(tenant)
        return None if found is None else ExecutionControl(found[0], core=found[1])

    def _halt(self, tenant: Tenant) -> str:
        control = self._control(tenant)
        if control is None:
            return TEXTS["halted"]          # the tenant database does not exist yet: nothing can act, and a new one starts halted
        try:
            control.set_halted(True, reason=WEARER_HALT_REASON, now=self._clock.now())
        except Exception:
            logger.exception("A wearer halt could not be written.")
            return TEXTS["halt_failed"]
        return TEXTS["halted"]

    def _resume(self, tenant: Tenant) -> str:
        control = self._control(tenant)
        if control is None:
            return TEXTS["resume_refused"]
        try:
            if not control.is_halted() or control.reason() != WEARER_HALT_REASON:
                return TEXTS["resume_refused"]
            control.set_halted(False, reason="wearer_resume", now=self._clock.now())
        except Exception:
            logger.exception("A wearer resume failed.")
            return TEXTS["resume_refused"]
        return TEXTS["resumed"]

    async def _leave(self, tenant: Tenant) -> str:
        self._halt(tenant)                                               # belt and braces: nothing may act while leaving
        left = (self._registry.leave(discord_id=tenant.discord_id, now=self._clock.now()) if tenant.discord_id else
                self._registry.leave_chaster(chaster_account_id=tenant.chaster_account_id, now=self._clock.now()))
        await self._supervisor.stop_tenant(tenant.id)
        if left is None:
            return TEXTS["accept_failed"]
        told = bool(tenant.lock_id) and self._tell_owner(
            f"left:{tenant.id}", f"{tenant.display_name} has left. Their lock is still locked in your keyholder account and I no longer act on it. "
                                 "Please unlock it in Chaster.")
        return TEXTS["left"] + (TEXTS["left_locked"] if told else "")

    def _tell_owner(self, key: str, text: str) -> bool:
        if self.notify_owner is None:
            return False
        try:
            self.notify_owner(f"{key}:{int(self._clock.now().timestamp())}", text)
            return True
        except Exception:
            logger.exception("The owner could not be told about a wearer's lock.")
            return False

    # ------------------------------------------------------------------ lock pairing (wearer side)

    def _lock_command(self, tenant: Tenant, command: str) -> str:
        if self._pairing is None or not tenant.lock_id:
            return TEXTS["no_lock"]
        if command == "reject lock":
            if self._pairing.reject_by_wearer(tenant) and self._tell_owner(
                    f"lock_rejected:{tenant.id}", f"{tenant.display_name} disconnected their lock from the bot, so nothing acts on it any more. It is still "
                                                  "locked in your keyholder account. If they want out, unlock it in Chaster."):
                return TEXTS["lock_rejected"] + TEXTS["left_locked"]
            return TEXTS["lock_rejected"]
        if command == "confirm lock" and tenant.pairing_confirmed_at is not None:
            return TEXTS["nothing_to_confirm"]
        described = self._pairing.describe(tenant)                 # always checked live: never confirm a lock that is not held right now
        if described is None:
            return TEXTS["no_lock"]
        if described.outcome.value == "unavailable":
            return TEXTS["lock_unreachable"]
        if described.outcome.value == "not_managed":
            return TEXTS["lock_not_managed"]
        if command == "confirm lock":
            return TEXTS["lock_confirmed"] if self._pairing.confirm_by_wearer(tenant) else TEXTS["nothing_to_confirm"]
        state = "is confirmed" if tenant.pairing_confirmed_at is not None else "waits for you: send `confirm lock` if it is yours, otherwise `reject lock`"
        return f"Paired lock: '{described.title or 'untitled'}' of Chaster user {described.wearer_username or 'unknown'}. The pairing {state}."

    # ------------------------------------------------------------------ owner

    async def _locale_command(self, tenant: Tenant, text: str) -> str | None:
        """Slice 2 (owner, 2026-11-13): `timezone [IANA name]` and `holidays [country code|none]`. A change rebuilds the wearer's runtime, so
        quiet hours, check-in slots, the evaluated day and the release windows follow the new clock from the next cycle on."""
        parts = text.strip().split()
        if not parts or parts[0].lower() not in ("timezone", "holidays") or len(parts) > 2:
            return None
        kind = parts[0].lower()
        if tenant.is_tenant_zero:
            return TEXTS["locale_owner"]
        runtime = await self._supervisor.get_or_build(tenant.id)
        if runtime is None or runtime.tenant_id != tenant.id:
            return TEXTS["unavailable"]
        store = WearerLocaleStore(runtime.core)
        if len(parts) == 1:
            current = store.get()
            if kind == "timezone":
                return TEXTS["timezone_show"].format(current.timezone or "not set (the keyholder's is used)")
            shown = {None: "not set (the keyholder's are used)", "": "none"}.get(current.holiday_country, current.holiday_country)
            return TEXTS["holidays_show"].format(shown)
        now = self._clock.now()
        if kind == "timezone":
            value = valid_timezone(parts[1])
            if value is None:
                return TEXTS["timezone_invalid"]
            await asyncio.to_thread(store.set_timezone, value, now=now)
            reply = TEXTS["timezone_set"].format(value)
        else:
            value = await asyncio.to_thread(normalize_country, parts[1])
            if value is None:
                return TEXTS["holidays_invalid"]
            await asyncio.to_thread(store.set_holiday_country, value, now=now)
            reply = TEXTS["holidays_set"].format(value or "none")
        decision("settings", "The wearer changed their own settings.", **{kind: value})
        await self._supervisor.stop_tenant(tenant.id)          # the next reconcile rebuilds it with the new setting
        return reply

    def _owner_command(self, text: str) -> str | None:
        parts = text.strip().split()
        if not parts or parts[0].lower() != "invite":
            return None
        if self._admin is None or not self._owner:
            return _INVITE_TEXTS[AdminOutcome.OWNER_NOT_CONFIGURED]
        if len(parts) < 3:
            return TEXTS["invite_usage"]
        # The sender is tenant zero's verified Discord identity, i.e. the owner: act as OWNER_USER_ID.
        result = self._admin.invite(actor=self._owner, display_name=" ".join(parts[2:]), discord_id=parts[1])
        return _INVITE_TEXTS.get(result.outcome, "Refused.")

    async def _log_db(self, tenant: Tenant) -> Database | None:
        if tenant.is_tenant_zero:
            return self._zero_db
        found = self._tenant_core(tenant)
        return None if found is None else Database(found[0], core=found[1])


class InvitationNotifier:
    """Delivers pending invitation DMs. A failed delivery is retried on the next pass; a delivered one is marked once."""

    def __init__(self, *, registry: TenantRegistry, send: Callable[[str, str], Awaitable[bool]], clock: Clock) -> None:
        self._registry = registry
        self._send = send
        self._clock = clock
        self._failed: set[str] = set()       # logged once, not on every 30-second pass

    async def run_once(self) -> int:
        delivered = 0
        for tenant in self._registry.pending_invitations():
            if not tenant.discord_id:
                continue                     # invited over Chaster: the invitation went into their Chaster conversation (owner, 2026-11-28)
            try:
                ok = await self._send(tenant.discord_id, invitation_text(tenant.display_name))
            except Exception:
                logger.exception("Delivering an invitation failed.")
                ok = False
            if ok:
                decision("join", "The invitation was sent by DM.", tenant=tenant.id, name=tenant.display_name)
                self._failed.discard(tenant.id)
            elif tenant.id not in self._failed:
                decision("join", "The invitation could not be sent by DM; it is tried again on every pass.", tenant=tenant.id, name=tenant.display_name)
                self._failed.add(tenant.id)
            if ok and self._registry.mark_invite_notified(tenant.id, now=self._clock.now()):
                delivered += 1
        return delivered

    async def run(self, interval_seconds: float = 30.0) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The invitation pass failed; will retry.")
            await asyncio.sleep(interval_seconds)
