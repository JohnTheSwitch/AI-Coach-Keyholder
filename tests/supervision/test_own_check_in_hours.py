"""D187 (owner, 2026-12-12): a wearer's own check-in hours, and a missed check-in excused afterwards. Invented data."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from schedule_windows.windows import WindowConfig
from supervision.check_in_window import get_check_in_window, set_check_in_window
from supervision.checkin_schedule import slots_for_day
from supervision.checkins import excuse_missed_check_in
from tests.lines.test_lines import core

U = "wearer"
NY = ZoneInfo("America/New_York")
CFG = WindowConfig(tz=NY, quiet_start=time(22, 0), quiet_end=time(7, 0), work_start=time(9, 0), work_end=time(17, 0), holiday_country=None)
FRI = date(2026, 12, 11)
NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


def local(t):
    return t.astimezone(NY).time()


def test_their_hours_hold_also_in_work_time() -> None:
    usual = slots_for_day(CFG, FRI, 2, lambda: 0.5, answer_window=timedelta(hours=1))
    assert all(local(t) >= time(17, 0) for t in usual)
    own = slots_for_day(CFG, FRI, 2, lambda: 0.5, answer_window=timedelta(hours=1), own=(time(15, 0), time(17, 0)))
    assert len(own) == 2 and all(time(15, 0) <= local(t) < time(17, 0) for t in own)
    late = slots_for_day(CFG, FRI, 1, lambda: 0.99, answer_window=timedelta(hours=1), own=(time(20, 0), time(23, 0)))
    assert all(local(t) <= time(21, 0) for t in late)                      # the answer never runs into quiet hours


def test_setting_and_clearing(tmp_path) -> None:
    db = core(tmp_path)
    assert get_check_in_window(db, U) is None
    set_check_in_window(db, U, time(15, 0), time(17, 0), reason="test", now=NOW)
    assert get_check_in_window(db, U) == (time(15, 0), time(17, 0))
    with pytest.raises(ValueError):
        set_check_in_window(db, U, time(15, 0), time(15, 30), reason="test", now=NOW)
    with pytest.raises(ValueError):
        set_check_in_window(db, U, time(15, 0), None, reason="test", now=NOW)
    set_check_in_window(db, U, None, None, reason="test", now=NOW)
    assert get_check_in_window(db, U) is None


def test_excusing_a_missed_check_in(tmp_path) -> None:
    db = core(tmp_path)
    with db.transaction() as tx:
        for slot, (cid, status) in enumerate((("m", "missed"), ("a", "answered"))):
            tx.execute("INSERT INTO check_ins (id, user_id, local_date, slot_index, level, due_at, status, created_at, updated_at) "
                       "VALUES (?, ?, '2026-12-11', ?, 1, ?, ?, ?, ?)", (cid, U, slot, NOW.isoformat(), status, NOW.isoformat(), NOW.isoformat()))
    assert excuse_missed_check_in(db, user_id=U, check_in_id="a", reason="test", now=NOW) is None
    assert excuse_missed_check_in(db, user_id="someone else", check_in_id="m", reason="test", now=NOW) is None
    assert excuse_missed_check_in(db, user_id=U, check_in_id="m", reason="sent while they were busy", now=NOW) == "2026-12-11"
    with db.transaction() as tx:
        assert tx.fetch_one("SELECT status FROM check_ins WHERE id = 'm'")["status"] == "skipped"
        event = tx.fetch_one("SELECT event_type, payload_json FROM domain_events ORDER BY rowid DESC LIMIT 1")
    assert event["event_type"] == "check_in.voided" and '"m"' in event["payload_json"]
    assert excuse_missed_check_in(db, user_id=U, check_in_id="m", reason="again", now=NOW) is None


def test_a_check_in_in_their_own_hours_goes_out_also_in_work_time(tmp_path) -> None:
    """D215 (live, 2026-12-10..15): their own hours lay in work time; each check-in was scheduled there and skipped at its due moment."""
    from datetime import timedelta as _td
    from tests.supervision.test_checkins import MON, Env, local as at
    e = Env(tmp_path)
    e.svc.own_hours = lambda: (time(13, 0), time(15, 0))
    t = at(MON, 9)
    while t < at(MON, 21):
        e.svc.tick(t)
        t += _td(minutes=5)
    inside = [r for r in e.rows() if r["slot_index"] < 90 and at(MON, 13) <= datetime.fromisoformat(r["due_at"].replace("Z", "+00:00")) < at(MON, 15)]
    assert inside and all(r["status"] != "skipped" for r in inside), [(r["due_at"], r["status"]) for r in e.rows()]
    assert e.sender.sent
