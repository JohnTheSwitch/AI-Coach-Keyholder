"""D218 (owner, 2026-12-17: "give him 3 hours"): another wearer's own time to answer a check-in. Made-up ids; no network."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.config import Config
from infrastructure.database import Database as CoreDatabase
from system.tenant_factory import tenant_config
from system.wearer_locale import WearerLocale, WearerLocaleStore
from tests.migrated import apply_all_migrations

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)


def test_the_wearers_own_time_replaces_the_configured_one(tmp_path) -> None:
    base = Config(discord_token="t", db_path=tmp_path / "owner.db")
    assert tenant_config(base, db_path=tmp_path / "w.db", wearer_user_id="w").checkin_response_timeout_minutes == 60
    own = tenant_config(base, db_path=tmp_path / "w.db", wearer_user_id="w", locale=WearerLocale(check_in_answer_minutes=180))
    assert own.checkin_response_timeout_minutes == 180 and base.checkin_response_timeout_minutes == 60


def test_it_is_stored_and_kept_within_bounds(tmp_path) -> None:
    core = CoreDatabase(tmp_path / "w.db")
    apply_all_migrations(core)
    store = WearerLocaleStore(core)
    store.set_timezone("America/New_York", now=NOW)
    store.set_check_in_answer_minutes(180, now=NOW)
    assert store.get() == WearerLocale("America/New_York", None, 180)
    for bad in (5, 13 * 60):
        with pytest.raises(ValueError):
            store.set_check_in_answer_minutes(bad, now=NOW)
    assert store.get().check_in_answer_minutes == 180
