"""D151 (owner, 2026-12-08: "Yes for both"): the wearer's week through `schedule`: PE days, days without the daily task, optional-task days."""

from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from infrastructure.database import Database
from opt_outs.service import OptOuts
from schedule_settings.service import ScheduleSettings, WeekDays, week_days_for

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)


def _core(tmp_path):
    core = Database(tmp_path / "d.db")
    with core.raw_connection() as conn:
        for path in sorted((ROOT / "database" / "migrations").glob("*.sql")):
            conn.executescript(path.read_text(encoding="utf-8"))
        conn.commit()
    return core


def _settings(tmp_path, *, locked=None):
    core = _core(tmp_path)
    s = ScheduleSettings(core, db_path=tmp_path / "d.db", user_id="u", default_end=time(16, 30), valid=lambda end: None)
    opt = None
    if locked is not None:
        opt = OptOuts(core, locked=lambda user: locked, local_clock=lambda t: t.strftime("%H:%M"))
        opt.register_schedule(s.apply_change, label=s.describe)
        s.request_change = opt.request_off
    return core, s, opt


def test_a_new_wearer_starts_with_none_and_sets_them(tmp_path) -> None:
    core, s, _ = _settings(tmp_path)
    assert not week_days_for(tmp_path / "d.db", "pe") and not s.week["no_task"] and not s.week["optional"]
    assert "PE days (a school exemption of a day or less is approved on them): none." in s.command("u", "schedule", NOW)
    assert s.command("u", "schedule pe wed fri", NOW).startswith("Done.")
    assert s.command("u", "schedule no task tue", NOW).startswith("Done.")
    assert s.command("u", "schedule optional mon thu", NOW).startswith("Done.")
    assert s.week["pe"] == frozenset({2, 4}) and 1 in s.week["no_task"] and s.week["optional"] == frozenset({0, 3})
    assert week_days_for(tmp_path / "d.db", "pe") is s.week["pe"]                       # one live set per database: obedience sees it at once
    assert "Wednesday and Friday" in s.command("u", "schedule pe", NOW)
    assert s.command("u", "schedule pe none", NOW).startswith("Done.") and not s.week["pe"]
    assert s.command("u", "schedule pe sunday", NOW).startswith("Done.") and s.week["pe"] == frozenset({6})
    with core.transaction() as tx:
        assert tx.fetch_one("SELECT COUNT(*) AS n FROM domain_events WHERE event_type = 'schedule_settings.week_day_changed'")["n"] >= 6


def test_unknown_days_and_other_users_change_nothing(tmp_path) -> None:
    _core_, s, _ = _settings(tmp_path)
    assert s.command("other", "schedule pe wed", NOW) is None
    assert "I don't know the day" in s.command("u", "schedule pe someday", NOW) and not s.week["pe"]
    assert s.command("u", "schedule mon 15:00", NOW).startswith("Done.")               # the day ends still work


def test_while_locked_an_easier_week_waits_24_hours(tmp_path) -> None:
    core, s, opt = _settings(tmp_path, locked=True)
    s.seed_week({"no_task": {1}}, NOW)
    reply = s.command("u", "schedule no task tue sun", NOW)
    assert "isn't done at once" in reply and "Sunday as a day without the daily task" in reply
    assert s.week["no_task"] == frozenset({1})                                           # nothing yet
    assert s.command("u", "schedule no task none", NOW).startswith("Done.") and not s.week["no_task"]   # harder: at once
    assert s.command("u", "schedule optional mon", NOW).startswith("Done.") and s.week["optional"] == frozenset({0})   # more tasks: at once
    opt.tick(NOW + timedelta(hours=24, minutes=1))
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT id, status FROM opt_out_requests WHERE switch LIKE 'schedule:week:%'")
    assert row["status"] == "asked"
    assert opt.press(user_id="u", row_id=row["id"], action="yes", now=NOW + timedelta(hours=25)).startswith("Done.")
    assert s.week["no_task"] == frozenset({6})


def test_unlocked_it_is_at_once(tmp_path) -> None:
    _c, s, _ = _settings(tmp_path, locked=False)
    assert s.command("u", "schedule pe wed fri", NOW).startswith("Done.") and s.week["pe"] == frozenset({2, 4})


def test_the_seed_never_brings_back_a_day_he_switched_off(tmp_path) -> None:
    _c, s, _ = _settings(tmp_path)
    assert sorted(s.seed_week({"pe": {2, 4}, "no_task": {1}, "optional": {0, 3}}, NOW)) == [
        ("no_task", 1), ("optional", 0), ("optional", 3), ("pe", 2), ("pe", 4)]
    s.command("u", "schedule pe wed", NOW)
    assert s.seed_week({"pe": {2, 4}}, NOW) == [] and s.week["pe"] == frozenset({2})


def test_the_live_set_behaves_like_the_frozenset_it_replaced() -> None:
    days = WeekDays({1, 3})
    assert 1 in days and 2 not in days and bool(days) and list(days) == [1, 3] and len(days) == 2 and days == frozenset({1, 3})
    assert not WeekDays()


def test_the_wiring_reads_the_wearers_own_settings() -> None:
    wiring = (ROOT / "system" / "obedience_wiring.py").read_text(encoding="utf-8")
    assert 'week_days_for(core.db_path, "no_task")' in wiring and 'week_days_for(core.db_path, "optional")' in wiring
    factory = (ROOT / "system" / "tenant_factory.py").read_text(encoding="utf-8")
    assert 'service.school_days = week_days_for(path, "pe")' in factory
    bot = (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8")
    assert 'exemption_service.school_days = week_days_for(config.db_path, "pe")' in bot
    assert 'schedule.seed_week({"pe": {2, 4}, "no_task": {1}, "optional": {0, 3}}, clock.now())' in bot
