"""
chaster/self_lock.py

Single-account mode (owner, 2026-12-05: "make it available that other people installing this on their own pc can use their own chaster
account and don't have to have a second one"; he chose "Own account + permissions"). The wearer locks himself (a self-lock, no keyholder)
with a lock permission contract that lets the WEARER freeze, unfreeze and edit extensions (D123, owner 2026-12-05: "When it is a self
lock, the system has to be able to change the extensions how it needs"); the bot acts through that same, his own, account.

Pure checks of one `GET /locks/{lockId}` body (verified live 2026-11-03 for the wearer: `role`, `keyholder`, `permissions.grants[]` with
`resource` and `subjects` {wearer: [verbs], keyholder: [verbs]}). Nothing here calls Chaster. Unknown or ill-typed fields always mean "no"
(fail closed): a lock this cannot confirm is a lock nothing acts on.
"""

from __future__ import annotations

from typing import Any

__all__ = ["FREEZE", "UNFREEZE", "EDIT_EXTENSIONS", "WEARER_CONTROL", "SelfLockCheck", "check_self_lock", "is_self_lock", "wearer_may", "wearer_grants"]

FREEZE, UNFREEZE, EDIT_EXTENSIONS = "lock.freeze", "lock.unfreeze", "lock.extensions.edit"
WEARER_CONTROL = (FREEZE, UNFREEZE, EDIT_EXTENSIONS)


class SelfLockCheck:
    OK = "ok"
    NOT_SELF_LOCK = "not_self_lock"           # another lock, not worn by this account, or it has a keyholder
    NO_PERMISSION = "no_permission"           # the contract does not let the wearer freeze, unfreeze AND edit extensions
    NOT_LOCKED = "not_locked"


def wearer_grants(permissions: Any) -> dict[str, frozenset[str]]:
    """resource -> the verbs the WEARER holds on it, from a lock's `permissions` (empty for anything odd)."""
    grants = permissions.get("grants") if isinstance(permissions, dict) else None
    out: dict[str, frozenset[str]] = {}
    for grant in grants if isinstance(grants, list) else ():
        if not isinstance(grant, dict) or not isinstance(grant.get("resource"), str) or not isinstance(grant.get("subjects"), dict):
            continue
        verbs = grant["subjects"].get("wearer")
        if isinstance(verbs, list):
            out[grant["resource"]] = frozenset(v for v in verbs if isinstance(v, str))
    return out


def wearer_may(raw: Any, resource: str) -> bool:
    """True only when the lock's contract gives the wearer `edit` on `resource` (the verb Chaster uses for these grants)."""
    return isinstance(raw, dict) and "edit" in wearer_grants(raw.get("permissions")).get(resource, frozenset())


def is_self_lock(raw: Any) -> bool:
    """Worn by the connected account and with NO keyholder: `role` wearer and a `keyholder` field that is present and null."""
    return isinstance(raw, dict) and raw.get("role") == "wearer" and "keyholder" in raw and raw["keyholder"] is None


def check_self_lock(raw: Any, *, lock_id: str | None = None) -> str:
    """One lock body: OK when it is `lock_id` (if given), a self-lock of this account, its wearer may freeze, unfreeze and edit extensions,
    and it is locked."""
    if not isinstance(raw, dict) or (lock_id is not None and raw.get("_id") != lock_id) or not is_self_lock(raw):
        return SelfLockCheck.NOT_SELF_LOCK
    if not all(wearer_may(raw, resource) for resource in WEARER_CONTROL):
        return SelfLockCheck.NO_PERMISSION
    if raw.get("status") != "locked":
        return SelfLockCheck.NOT_LOCKED
    return SelfLockCheck.OK
