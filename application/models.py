"""
application/models.py

Channel-agnostic data structures for the application layer. Nothing
here imports `discord` or any other channel-specific package -- an
adapter (bot/discord_bot.py today, something else later) is responsible
for translating its own message type into IncomingMessage and
OutgoingMessage.text back into whatever it sends.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


def new_id() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, kw_only=True)
class IncomingMessage:
    """What an adapter hands to ApplicationService.handle_message() --
    everything the application layer needs, and nothing specific to
    Discord (or any other channel)."""
    channel: str            # 'discord' today; a plain string, not a channel-specific enum, deliberately extensible
    external_user_id: str    # the channel's own identifier for the sender (e.g. Discord user id, as a string)
    text: str
    received_at: datetime
    external_message_id: str | None = None
    """The channel's own stable identifier for THIS message (e.g.
    Discord's message.id, as a string) -- None for any caller that
    doesn't have one available. Added specifically so a mutable-state
    command (advanced_mode's two-stage transition, needing two
    independently-auditable consent references) can build one from the
    actual message that triggered it, without a general-purpose
    consent module or table -- see application/service.py's own
    `_consent_id_for()`."""
    images: tuple[bytes, ...] = ()
    """Owner, 2026-12-03 (the morning Sleep Score screenshot): pictures attached to the message, already downloaded and size-capped by the
    adapter. Only the readers look at them: the Sleep Score, Duolingo, and a seal check while one is open (D168)."""
    pictures_unread: int = 0
    """D168: pictures that came with the message and could not be opened."""


@dataclass(frozen=True, kw_only=True)
class EmbedField:
    """One name/value field within an EmbedSpec. Channel-agnostic --
    maps to whatever rich-field concept (if any) an adapter's own
    channel supports."""
    name: str
    value: str


@dataclass(frozen=True, kw_only=True)
class ActionSpec:
    """A channel-agnostic button (Phase J1). `action_id` is the stable identifier the channel hands back when it is pressed (on Discord
    the persistent button's custom id, matched by a registered handler); `style` is one of "primary", "secondary", "success", "danger".
    A channel without buttons simply ignores actions and shows `OutgoingMessage.text`, which always describes the choice."""
    action_id: str
    label: str
    style: str = "secondary"


@dataclass(frozen=True, kw_only=True)
class EmbedSpec:
    """A plain, channel-agnostic description of a rich/structured
    reply -- NOT a `discord.Embed` (this module imports no channel
    package, deliberately, per its own header docstring). `color` is
    one of a small fixed set of semantic names ("red", "blue",
    "green") rather than a raw hex code or a Discord-specific color
    object -- an adapter maps the name to whatever its own channel
    expects (bot/discord_bot.py maps these to `discord.Color.red()`
    etc.). A channel with no rich-message concept at all can simply
    ignore this and fall back to `OutgoingMessage.text`."""
    title: str
    description: str | None = None
    color: str = "blue"                 # owner, 2026-11-17: also "purple", "grey", "gold", "orange" (visuals/style.py COLORS)
    fields: tuple[EmbedField, ...] = ()
    card: dict | None = None            # owner, 2026-11-17: a picture drawn by visuals/cards.py at delivery ({"type": "task" | "week", ...})


@dataclass(frozen=True, kw_only=True)
class OutgoingMessage:
    """What ApplicationService.handle_message() returns -- an adapter
    sends `.text` however its channel sends text. `embed`, when
    present, is an optional, richer, channel-agnostic alternative
    rendering an adapter MAY use instead of (or alongside) `.text` --
    `.text` is always populated too (never embed-only), so an adapter
    with no embed support can always fall back to it safely."""
    text: str
    embed: EmbedSpec | None = None
    actions: tuple[ActionSpec, ...] = ()            # Phase J1: buttons (channel-agnostic), only for flows that register a handler
    from_model: bool = False                         # 2026-11-13: the conversation model wrote this reply (stored, so a restart restores only those)
    followups: tuple["OutgoingMessage", ...] = ()     # owner, 2026-11-14: further messages sent right after this one, each with its own buttons
    held: bool = False                               # D189: answered together with their next message; nothing is sent for this one


# D189 (owner, 2026-12-12: "does the bot every single time answer exactly the number of messages it received?"): set by a transport while it hands on
# a message that has another one from the same person right behind it. The model's reply then waits and answers them together; code still answers each
# at once. asyncio.to_thread carries it into the worker thread.
more_follows: ContextVar[bool] = ContextVar("more_follows", default=False)


@dataclass(kw_only=True)
class UserAccount:
    """
    The application layer's own identity record -- NOT a domain-module
    concept. No table in trust_manager/penalty_engine/recovery_plan/
    goal_management references this id; those modules remain
    single-user and unscoped, exactly as they were before this layer
    existed. See application/README.md for why.
    """
    id: str = field(default_factory=new_id)
    created_at: datetime
    last_seen_at: datetime


class OnboardingStep(StrEnum):
    """
    docs/architecture/user_onboarding_technical_design.md's own state
    machine. Persisted (never held only in memory) so a bot restart
    resumes correctly from whatever a user's `user_preferences` row
    already says -- no separate "resume" logic exists, or needs to,
    because the next incoming message simply re-reads this same
    persisted state.
    """
    LANGUAGE = "language"
    AI_GENDER = "ai_gender"
    PERSONALITY = "personality"
    COMPLETE = "complete"


@dataclass(kw_only=True)
class UserPreferences:
    """
    One row per UserAccount (migration 013). `language`/`ai_gender`/
    `identity_id` are `None` until that step of onboarding is actually
    answered -- reaching `onboarding_step=COMPLETE` is what guarantees
    all three are set, not a NOT NULL constraint (see the migration's
    own comment for why validation lives in code, not the schema).

    Explicitly NOT read by anything communication-related yet --
    `identity_id` is a stored preference, not a wired input to any
    message-phrasing pipeline (ai_identity_technical_design.md's own
    communication layer remains unapproved for implementation).
    """
    user_id: str
    onboarding_step: OnboardingStep
    language: str | None = None
    ai_gender: str | None = None
    identity_id: str | None = None
    created_at: datetime
    updated_at: datetime

