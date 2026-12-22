"""
tenancy/models.py

Plain values of the tenancy layer (v0.39 Phase E1). A tenant is one managed person with their own isolated SQLite database; `tenant_0` is the
existing system (the owner), registered unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

__all__ = ["TenantStatus", "RemovedBy", "Tenant", "TENANT_ZERO_ID", "DEFAULT_TENANT_CAP", "WEARER_HALT_REASON"]

TENANT_ZERO_ID = "tenant_0"
WEARER_HALT_REASON = "wearer_halt"     # a halt the WEARER set; only the wearer may clear it
DEFAULT_TENANT_CAP = 5            # counts every non-removed tenant, tenant zero included


class TenantStatus(StrEnum):
    INVITED = "invited"           # the keyholder invited the person; nothing is managed yet
    ACTIVE = "active"             # the wearer accepted; management and polling are allowed
    SUSPENDED = "suspended"       # paused by the keyholder: management and polling are off
    REMOVED = "removed"           # terminal: removed by the keyholder or the wearer left


class RemovedBy(StrEnum):
    KEYHOLDER = "keyholder"
    WEARER = "wearer"


@dataclass(frozen=True, kw_only=True)
class Tenant:
    id: str
    display_name: str
    discord_id: str | None
    chaster_account_id: str | None
    lock_id: str | None
    db_file: str
    status: TenantStatus
    is_tenant_zero: bool
    invited_at: datetime | None
    accepted_at: datetime | None
    removed_at: datetime | None
    removed_by: RemovedBy | None
    created_at: datetime
    updated_at: datetime
    pairing_confirmed_at: datetime | None = None
    archived_at: datetime | None = None
    archive_file: str | None = None
    moved_to_discord_at: datetime | None = None

    @property
    def joined_over_chaster(self) -> bool:
        """They are their Chaster account: it accepted the invitation and proves the lock is theirs. Still true after a move to Discord (D275)."""
        return bool(self.chaster_account_id) and (not self.discord_id or self.moved_to_discord_at is not None)

    @property
    def is_managed(self) -> bool:
        """Management, polling and execution are allowed only for an ACTIVE tenant."""
        return self.status is TenantStatus.ACTIVE

    @property
    def lock_ready(self) -> bool:
        """The tenant's lock may be observed and acted on: managed, paired and the pairing confirmed."""
        return self.is_managed and bool(self.lock_id) and bool(self.chaster_account_id) and self.pairing_confirmed_at is not None
