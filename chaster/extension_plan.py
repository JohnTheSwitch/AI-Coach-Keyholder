"""
chaster/extension_plan.py

The review-settings plan (v0.39 Phase I2): a PURE function from a freshly read `LockConfiguration` to the complete body for
`POST /locks/{lockId}/extensions` and an exact list of what changes. Nothing here talks to Chaster.

The body is the COMPLETE extension list, because Chaster replaces the lock's extensions with what it receives: every extension is sent
back with the `slug`, `config`, `mode` and `regularity` it was read with. Inside `config.peerVerification` of the two review extensions
(`tasks`, `verification-picture`) exactly three fields are set: `enabled` = true, `visibility` = `all_members` (community review) and
`punishments` = [] (no Chaster-side penalty; a rejected check is handled only by this engine). Every other field, including any other
key inside `peerVerification`, is sent back as read. Peer verification has to be on for community review to happen at all, so a check
that is switched off is switched on (the dry run shows it).

The plan refuses (and nothing may be sent) when the body could not be rebuilt faithfully: an extension without a valid `mode` or
`regularity`, a partner extension (its `partnerConfigurationToken` is not readable), or (forward plan only) a missing review extension (I2 never adds
extensions).

`plan_review_revert()` (Phase I3, widened 2026-11-03) makes Chaster stop asking for photos: it removes `verification-picture`, switches
`temporary-opening`'s picture requirements off and the tasks' peer verification and `verificationRequired` / `codeRequired` off; every
other extension is sent back as read (see its docstring). Used when the wearer declines or revokes consent to community review, and by
`extension-review --revert`.

`plan_id` is the first 16 hex characters of the SHA-256 of the canonical body. The write path recomputes it from a fresh read and only
sends when it equals the id the owner saw in the dry run, so what was reviewed is exactly what is sent, and a lock that changed in between
is refused.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field

from chaster.extension_config import (PRIVATE_VISIBILITY, REVIEW_EXTENSIONS, TARGET_VISIBILITY, LockConfiguration, Punishment,
                                      _peer_verification)

__all__ = ["EXTENSION_MODES", "PICTURE_EXTENSION", "PICTURE_DEPENDENT_FLAGS", "FieldChange", "ReviewPlan", "plan_review_update",
           "plan_review_revert", "canonical_digest", "plan_add_tasks", "TASKS_EXTENSION", "TASKS_SLUG", "owner_lock_settings",
           "HYGIENE_PICTURE_BELOW"]

EXTENSION_MODES = ("cumulative", "non_cumulative", "turn", "unlimited")      # LockExtensionConfigDto.mode
PLAN_ID_LENGTH = 16


@dataclass(frozen=True, kw_only=True)
class FieldChange:
    slug: str
    field: str            # e.g. "peerVerification.visibility"
    before: str
    after: str


@dataclass(frozen=True, kw_only=True)
class ReviewPlan:
    lock_id: str
    plan_id: str
    changes: tuple[FieldChange, ...]
    unchanged: tuple[str, ...]                      # slugs sent back exactly as read
    refusal: str | None                             # e.g. "partner_extension:foo"; nothing may be sent when set
    body: dict = field(repr=False, compare=False)   # {"extensions": [...]}; may contain task texts, never logged

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)


def canonical_digest(body: dict) -> str:
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:PLAN_ID_LENGTH]


def _punishments_text(punishments: tuple[Punishment, ...]) -> str:
    return "[" + ", ".join(p.label() for p in punishments) + "]"


def _enabled_text(value: bool | None) -> str:
    return {True: "on", False: "off"}.get(value, "unset")


def plan_review_update(config: LockConfiguration) -> ReviewPlan:
    """Community review: peer verification on, visibility `all_members`, no Chaster punishments."""
    target = {"enabled": True, "visibility": TARGET_VISIBILITY, "punishments": []}

    def forward(ext, cfg: dict) -> list[FieldChange]:
        if ext.slug not in REVIEW_EXTENSIONS:
            return []
        before = ext.peer_verification
        pv = dict(cfg.get("peerVerification")) if isinstance(cfg.get("peerVerification"), dict) else {}
        pv.update(copy.deepcopy(target))
        cfg["peerVerification"] = pv
        after = _peer_verification(pv)
        changes = []
        for name, old, new in (
                ("peerVerification.enabled", _enabled_text(before.enabled if before else None), _enabled_text(after.enabled)),
                ("peerVerification.visibility", (before.visibility if before else None) or "unset", after.visibility or "unset"),
                ("peerVerification.punishments", _punishments_text(before.punishments if before else ()), _punishments_text(after.punishments))):
            if old != new:
                changes.append(FieldChange(slug=ext.slug, field=name, before=old, after=new))
        return changes

    return _plan(config, forward)


PICTURE_EXTENSION = "verification-picture"
PICTURE_DEPENDENT_FLAGS = {"temporary-opening": ("requireVerificationPictureBefore", "requireVerificationPictureAfter")}


def plan_review_revert(config: LockConfiguration) -> ReviewPlan:
    """A declined or revoked consent (or `extension-review --revert`): Chaster stops asking for photos on this lock, and nobody but the
    keyholder sees the task photos that already exist. Exactly these changes, each only when it is not already in that state:

    - `verification-picture` is REMOVED from the extension list: its photo requests come from the extension itself (its config has no
      on/off switch), so removing it is the only way to stop them;
    - every other extension's own "verification picture" requirement is switched off explicitly rather than trusting Chaster to default it
      (`temporary-opening`: `requireVerificationPictureBefore` / `requireVerificationPictureAfter` -> false);
    - `tasks`: `peerVerification.enabled` -> false and `peerVerification.visibility` -> `keyholder` (`punishments` are left as they are),
      and every task item's `verificationRequired` and `codeRequired` -> false (TaskItem, OpenAPI 0.35.0); task text, points and duration
      stay exactly as read.

    Every other extension (`pillory`, `link`, ...) and every other field is sent back exactly as read; nothing is added. A lock that never
    had `verification-picture` is fine (the revert does not require it)."""

    return _plan(config, _no_photos, remove=(PICTURE_EXTENSION,), require_review_extensions=False)


def _no_photos(ext, cfg: dict) -> list[FieldChange]:
    """The changes of `plan_review_revert` on one extension."""
    changes: list[FieldChange] = []
    for flag in PICTURE_DEPENDENT_FLAGS.get(ext.slug, ()):
        if cfg.get(flag) is True:
            cfg[flag] = False
            changes.append(FieldChange(slug=ext.slug, field=flag, before="on", after="off"))
    if ext.slug != "tasks":
        return changes
    pv = cfg.get("peerVerification")
    if isinstance(pv, dict):
        pv = dict(pv)
        if pv.get("enabled") is True:
            pv["enabled"] = False
            changes.append(FieldChange(slug="tasks", field="peerVerification.enabled", before="on", after="off"))
        if pv.get("visibility") is not None and pv.get("visibility") != PRIVATE_VISIBILITY:
            changes.append(FieldChange(slug="tasks", field="peerVerification.visibility", before=str(pv["visibility"]),
                                       after=PRIVATE_VISIBILITY))
            pv["visibility"] = PRIVATE_VISIBILITY
        cfg["peerVerification"] = pv
    if isinstance(cfg.get("tasks"), list):
        items = cfg["tasks"]
        for flag in ("verificationRequired", "codeRequired"):
            on = sum(1 for t in items if isinstance(t, dict) and t.get(flag) is True)
            if on:
                changes.append(FieldChange(slug="tasks", field=f"tasks[].{flag}", before=f"on for {on} of {len(items)} tasks",
                                           after="off"))
        cfg["tasks"] = [({**t, **{f: False for f in ("verificationRequired", "codeRequired") if t.get(f) is True}}
                         if isinstance(t, dict) else t) for t in items]
    return changes


# D163 (owner, 2026-12-10: "personalise his lock and tasks"): on another wearer's paired lock only the keyholder gives tasks. Chaster holds one task at
# a time, so one they assign themselves would keep the day's task out.
WEARER_TASK_SETTINGS = {"allowWearerToEditTasks": False, "allowWearerToConfigureTasks": False, "preventWearerFromAssigningTasks": True,
                        "allowWearerToChooseTasks": False}


def plan_wearer_lock(config: LockConfiguration, *, photos: bool, opening: dict | None = None) -> ReviewPlan:
    """Another wearer's paired lock as it must be: WEARER_TASK_SETTINGS on the tasks extension and, when the owner switched their photos off (D162),
    no verification pictures and no community vote, exactly as `plan_review_revert`. `opening` (D167, exemptions/self_opening.py): the hygiene opening's
    settings and waiting time that let them open it themselves on the weekend; None leaves them as read. Everything else is sent back as read."""

    def settings(ext, cfg: dict) -> list[FieldChange]:
        changes = [] if photos else _no_photos(ext, cfg)
        if ext.slug == TASKS_SLUG:
            for name, required in WEARER_TASK_SETTINGS.items():
                if cfg.get(name) != required:
                    changes.append(FieldChange(slug=ext.slug, field=name, before=str(cfg.get(name)), after=str(required)))
                    cfg[name] = required
        if ext.slug == OPENING_SLUG and opening is not None:
            for name, required in opening["config"].items():
                if cfg.get(name) != required:
                    changes.append(FieldChange(slug=ext.slug, field=name, before=str(cfg.get(name)), after=str(required)))
                    cfg[name] = required
        return changes

    plan = _plan(config, settings, remove=() if photos else (PICTURE_EXTENSION,), require_review_extensions=False)
    return plan if opening is None else _with_regularity(config, plan, opening["regularity"])


OPENING_SLUG = "temporary-opening"


def _with_regularity(config: LockConfiguration, plan: ReviewPlan, regularity) -> ReviewPlan:
    """The plan with the hygiene opening's waiting time changed as well."""
    extension = config.extension(OPENING_SLUG)
    if extension is None or plan.refusal is not None or extension.regularity == regularity:
        return plan
    body = copy.deepcopy(plan.body)
    next(e for e in body["extensions"] if e["slug"] == OPENING_SLUG)["regularity"] = int(regularity) if float(regularity).is_integer() else regularity
    return ReviewPlan(lock_id=plan.lock_id, plan_id=canonical_digest(body), unchanged=plan.unchanged, refusal=None, body=body,
                      changes=(*plan.changes, FieldChange(slug=OPENING_SLUG, field="regularity", before=str(extension.regularity), after=str(regularity))))


# What must hold on Chaster, by the owner's decision (docs/architecture/chaster_capability_map.md 6). chaster_execution/extension_guard.py keeps it true.
# Chaster's late-relock penalty stays 0: a relock that is late for a health reason must never cost time, and the bot judges overruns itself.
REQUIRED_SETTINGS = {"temporary-opening": {"penaltyTime": 0}}
# Owner, 2026-11-14 ("brat taming"): on the OWNER's own lock only, while hygiene Trust is below HYGIENE_PICTURE_BELOW, every hygiene opening
# ends with a verification picture (Chaster's code in it, reviewed like any verification picture); at or above it the bot switches that off
# again. Never on another wearer's lock (they never agreed to it), and only while the lock has the `verification-picture` extension: a consent
# revocation removes that extension, and then nothing here asks for a photo again. An unknown Trust score changes nothing.
from chaster.hygiene_policy import HYGIENE_PICTURE_BELOW  # noqa: E402  (one value for the plan and the relock-picture check)
PICTURE_AFTER = "requireVerificationPictureAfter"


def owner_lock_settings(hygiene_score: float | None) -> dict:
    """The owner-only settings for a hygiene Trust score ({} when unknown)."""
    if hygiene_score is None:
        return {}
    return {"temporary-opening": {PICTURE_AFTER: hygiene_score < HYGIENE_PICTURE_BELOW}}


def plan_extension_policy(config: LockConfiguration, *, owner_lock: bool = False, hygiene_score: float | None = None) -> ReviewPlan:
    """Moves each setting in REQUIRED_SETTINGS (and, on the owner's own lock with the verification-picture extension, `owner_lock_settings`)
    to its required value and sends every other extension back exactly as read."""
    owner_rules = owner_lock_settings(hygiene_score) if owner_lock and config.extension(PICTURE_EXTENSION) is not None else {}

    def enforce(ext, cfg: dict) -> list[FieldChange]:
        changes = []
        wanted = {**REQUIRED_SETTINGS.get(ext.slug, {}), **owner_rules.get(ext.slug, {})}
        for name, required in wanted.items():
            if cfg.get(name) != required:
                changes.append(FieldChange(slug=ext.slug, field=name, before=str(cfg.get(name)), after=str(required)))
                cfg[name] = required
        return changes

    return _plan(config, enforce, require_review_extensions=False)


def plan_opening_settings(config: LockConfiguration, *, opening_seconds, regularity) -> ReviewPlan:
    """The hygiene opening's length and regularity, for an approved exemption and for putting them back. The late-relock penalty stays as REQUIRED_SETTINGS says, and everything else is sent back as read."""

    def settings(ext, cfg: dict) -> list[FieldChange]:
        if ext.slug != "temporary-opening":
            return []
        changes = []
        for name, value in ((*REQUIRED_SETTINGS[ext.slug].items(), ("openingTime", opening_seconds))):
            if cfg.get(name) != value:
                changes.append(FieldChange(slug=ext.slug, field=name, before=str(cfg.get(name)), after=str(value)))
                cfg[name] = value
        return changes

    return _with_regularity(config, _plan(config, settings, require_review_extensions=False), regularity)


def _plan(config: LockConfiguration, transform, *, remove: tuple[str, ...] = (), require_review_extensions: bool = True) -> ReviewPlan:
    """The complete body: every extension in its read order, each config deep-copied and changed only by `transform(ext, cfg)`, which
    mutates `cfg` and returns the FieldChanges it made. An extension whose config ends up equal to what was read is `unchanged`; a slug in
    `remove` is left out of the body (recorded as a change). The forward plan requires both review extensions; the revert does not."""
    entries: list[dict] = []
    changes: list[FieldChange] = []
    unchanged: list[str] = []
    refusal: str | None = None
    present = {e.slug for e in config.extensions}
    for slug in REVIEW_EXTENSIONS if require_review_extensions else ():
        if slug not in present and refusal is None:
            refusal = f"missing_extension:{slug}"
    for ext in config.extensions:
        if refusal is None and ext.is_partner is True:
            refusal = f"partner_extension:{ext.slug}"
        if refusal is None and (ext.mode not in EXTENSION_MODES or ext.regularity is None or ext.regularity < 0):
            refusal = f"incomplete_extension:{ext.slug}"
        if ext.slug in remove:
            changes.append(FieldChange(slug=ext.slug, field="extension", before="present", after="removed"))
            continue
        cfg = copy.deepcopy(ext.config)
        changes += transform(ext, cfg)
        if cfg == ext.config:
            unchanged.append(ext.slug)
        entries.append({"slug": ext.slug, "config": cfg, "mode": ext.mode,
                        "regularity": int(ext.regularity) if isinstance(ext.regularity, float) and ext.regularity.is_integer() else ext.regularity})
    body = {"extensions": entries}
    return ReviewPlan(lock_id=config.lock_id, plan_id=canonical_digest(body), changes=tuple(changes), unchanged=tuple(unchanged),
                      refusal=refusal, body=body)


# Roadmap slice 6 (owner, 2026-11-13): `setup tasks` adds Chaster's Tasks extension for the proof spot checks, set up like the one added
# on the live lock on 2026-11-13 (docs/architecture/chaster_capability_map.md 8): community review on with no Chaster punishments, no points,
# no votes, the wearer can neither assign, choose nor edit tasks, and nothing happens on an abandoned task. It holds one plain task
# ("Show your lockbox"); the spot checks assign their own. No time action of any kind.
TASKS_SLUG = "tasks"
TASKS_EXTENSION = {
    "slug": TASKS_SLUG, "mode": "unlimited", "regularity": 3600,
    "config": {
        "tasks": [{"task": "Show your lockbox", "points": 0, "verificationRequired": True, "codeRequired": True}],
        "voteEnabled": False, "voteDuration": 43200, "startVoteAfterLastVote": False, "enablePoints": False, "pointsRequired": 0,
        "allowWearerToEditTasks": False, "allowWearerToConfigureTasks": False, "preventWearerFromAssigningTasks": True,
        "allowWearerToChooseTasks": False, "actionsOnAbandonedTask": [],
        "peerVerification": {"enabled": True, "visibility": TARGET_VISIBILITY, "punishments": []},
    },
}


def plan_add_tasks(config: LockConfiguration) -> ReviewPlan:
    """Every extension sent back exactly as read, plus TASKS_EXTENSION at the end. No change when the lock already has `tasks`."""
    plan = _plan(config, lambda _ext, _cfg: [], require_review_extensions=False)
    if config.extension(TASKS_SLUG) is not None or plan.refusal is not None:
        return plan
    body = {"extensions": [*plan.body["extensions"], copy.deepcopy(TASKS_EXTENSION)]}
    return ReviewPlan(lock_id=plan.lock_id, plan_id=canonical_digest(body), unchanged=plan.unchanged, refusal=None, body=body,
                      changes=(FieldChange(slug=TASKS_SLUG, field="extension", before="absent", after="added (community review, no points, no time actions)"),))
