"""D281: the weekdays of school holidays are free days."""

from __future__ import annotations

import io
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from cli import main as cli
from infrastructure.database import Database as CoreDatabase
from schedule_settings.service import DaysOff, ScheduleSettings, days_off_for
from schedule_windows.windows import WindowConfig, WindowKind, classify, discretionary_interval, is_non_working_day
from tests.migrated import apply_all_migrations

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)      # a Wednesday
U = "wearer"


def config(days_off):
    return WindowConfig.build(timezone_name="Europe/Prague", quiet_start="22:00", quiet_end="07:00", work_start="07:00", work_end="16:30",
                              holiday_country="CZ", days_off=days_off)


@pytest.fixture
def core(tmp_path):
    core = CoreDatabase(tmp_path / "h.db")
    apply_all_migrations(core)
    return core


@pytest.fixture
def schedule(core):
    return ScheduleSettings(core, db_path=core.db_path, user_id=U, default_end=time(16, 30), valid=lambda end: None)


def test_a_weekday_in_the_holidays_is_free_and_school_starts_again(core, schedule) -> None:
    cfg = config(days_off_for(core.db_path))
    assert classify(cfg, NOW) is WindowKind.WORK
    said = schedule.command(U, "schedule holidays 23.12. 3.1.", NOW)
    assert "23 Dec 2026 to 3 Jan 2027" in said
    assert classify(cfg, NOW) is WindowKind.DISCRETIONARY and is_non_working_day(cfg, date(2026, 12, 31))
    assert discretionary_interval(cfg, date(2026, 12, 23))[0] == cfg.to_utc(date(2026, 12, 23), time(7, 0))
    assert not is_non_working_day(cfg, date(2027, 1, 4)) and not is_non_working_day(cfg, date(2026, 12, 22))
    assert "School holidays" in schedule.command(U, "schedule", NOW)
    assert "No school holidays" in schedule.command(U, "schedule holidays none", NOW)
    assert classify(cfg, NOW) is WindowKind.WORK


def test_while_locked_his_own_change_waits(schedule) -> None:
    asked = []
    schedule.request_change = lambda user, key, now: asked.append(key) or "In 24 hours."
    assert schedule.command(U, "schedule holidays 2026-12-23 2027-01-03", NOW) == "In 24 hours."
    assert asked == ["schedule:holidays:2026-12-23:2027-01-03"] and schedule.days_off.spans(fresh=True) == ()
    change = asked[0].removeprefix("schedule:")
    assert schedule.describe(change) == "school holidays from 23 Dec 2026 to 3 Jan 2027"
    assert schedule.apply_change("someone else", change, NOW) == "That change couldn't be read; nothing changed."
    assert schedule.apply_change(U, change, NOW).startswith("Done.") and date(2026, 12, 24) in schedule.days_off


@pytest.mark.parametrize("words", ["", "23.12.", "3.1. 23.12.2026", "40.12. 3.1.", "soon later", "1.1.2026 1.12.2026", "2026-12-23 2028-01-01"])
def test_unreadable_days_change_nothing(schedule, words) -> None:
    schedule.command(U, f"schedule holidays {words}", NOW)
    assert schedule.days_off.spans(fresh=True) == ()


def test_overlapping_holidays_become_one(schedule) -> None:
    schedule.command(U, "schedule holidays 23.12. 30.12.", NOW)
    schedule.command(U, "schedule holidays 28.12. 3.1.", NOW)
    assert schedule.days_off.spans(fresh=True) == ((date(2026, 12, 23), date(2027, 1, 3)),)


def test_a_failed_read_is_a_usual_day() -> None:
    assert not is_non_working_day(config(DaysOff(lambda: 1 / 0)), date(2026, 12, 23))


def test_from_the_command_line(core, monkeypatch) -> None:
    monkeypatch.setattr(cli, "_wearer_db", lambda args, out, sources=None: (core, U, "tenant_0"))
    args = dict(first="2026-12-23", last="2027-01-03", yes=True)
    assert cli.run_school_holidays(SimpleNamespace(**(args | {"yes": False})), out=io.StringIO(), now=lambda: NOW) == 3
    assert cli.run_school_holidays(SimpleNamespace(**(args | {"last": "2026-12-01"})), out=io.StringIO(), now=lambda: NOW) == 3
    assert cli.run_school_holidays(SimpleNamespace(**args), out=io.StringIO(), now=lambda: NOW) == 0
    assert days_off_for(core.db_path).spans(fresh=True) == ((date(2026, 12, 23), date(2027, 1, 3)),)


def test_a_pe_day_in_the_holidays_is_no_school_exemption(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    from exemptions.service import ExemptionService
    core = CoreDatabase(tmp_path / "e.db")
    apply_all_migrations(core)
    service = ExemptionService(core.db_path, core=core, owner_user_id=U, penalties=None)
    service.local_zone, service.school_days = ZoneInfo("Europe/Prague"), frozenset({2})
    row = {"kind": "exemption", "category": "work_school", "hours": 8}
    assert service._school_day(row, NOW)
    service.days_off = {date(2026, 12, 23)}
    assert not service._school_day(row, NOW) and service._school_day(row, NOW + timedelta(days=7))
