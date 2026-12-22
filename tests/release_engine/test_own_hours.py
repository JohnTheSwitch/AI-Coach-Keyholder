"""D269 (live, 2026-12-15..22): another wearer's workday releases were drawn for hours the bot was off, so each moved a day further every morning.
With their own hours set, a workday release is drawn inside them; weekends and wearers without own hours are unchanged. Invented times."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone

from release_engine.scheduler import plan_target
from schedule_windows.windows import WindowKind, classify
from supervision.check_in_window import OwnHoursEnds, set_check_in_window
from tests.release_engine.test_service import CFG, MON, OK, PRAGUE, SEED, U, C, core, local, make, target_of  # noqa: F401

NOW = datetime(2026, 10, 12, 5, 0, tzinfo=timezone.utc)
END = time(16, 0)


def _own(core, base=None):  # noqa: F811
    set_check_in_window(core, U, time(14, 0), END, reason="test", now=NOW)
    ends = OwnHoursEnds(core.db_path, U, base, usual_end=CFG.work_end)
    return ends, replace(CFG, work_ends=ends)


def test_a_workday_release_falls_inside_their_own_hours(core) -> None:  # noqa: F811
    ends, cfg = _own(core)
    assert ends.until() == END and cfg.end_of_work(MON) == time(14, 0)
    for i in range(300):
        at = plan_target(local(MON, 8), os.urandom(32), cfg, 30, 210, END).astimezone(PRAGUE)
        assert at.date() == MON and time(14, 30) <= at.time() < END
        assert classify(cfg, at) is WindowKind.DISCRETIONARY


def test_a_weekend_release_is_drawn_as_before(core) -> None:  # noqa: F811
    _ends, cfg = _own(core)
    sat = date(2026, 10, 17)
    for i in range(50):
        seed = os.urandom(32)
        assert plan_target(local(sat, 6), seed, cfg, 30, 210, END) == plan_target(local(sat, 6), seed, CFG, 30, 210)


def test_after_their_hours_it_moves_to_the_next_day_not_later_today(core) -> None:  # noqa: F811
    _ends, cfg = _own(core)
    assert plan_target(local(MON, 17), SEED, cfg, 30, 210, END).astimezone(PRAGUE).date() == MON + timedelta(days=1)


def test_a_plan_made_for_later_is_moved_in_once_and_then_opens(core) -> None:  # noqa: F811
    engine = make(core)
    engine.earn_tokens(user_id=U, amount=1, reason_code="t", source_event_id="e", now=local(MON, 8))
    assert engine.ensure_plan(user_id=U, now=local(MON, 8))
    before = target_of(core)
    assert not engine.into_own_hours(user_id=U, now=local(MON, 9))               # no own hours: untouched
    ends, cfg = _own(core)
    engine = make(core, window_config=cfg)
    engine.until = ends.until
    assert engine.into_own_hours(user_id=U, now=local(MON, 9))
    target = target_of(core)
    assert target < before and time(14, 30) <= target.astimezone(PRAGUE).time() < END
    assert not engine.into_own_hours(user_id=U, now=local(MON, 9, 5))            # once
    assert engine.commit_authorization(user_id=U, gates=OK, now=target).status is C.AUTHORIZED


def test_own_hours_that_start_later_than_their_day_ends_change_nothing(core) -> None:  # noqa: F811
    set_check_in_window(core, U, time(18, 0), time(20, 0), reason="test", now=NOW)
    ends = OwnHoursEnds(core.db_path, U, None, usual_end=CFG.work_end)
    assert replace(CFG, work_ends=ends).end_of_work(MON) == CFG.work_end


def test_no_hours_or_no_table_is_the_usual_time(core, tmp_path) -> None:  # noqa: F811
    assert OwnHoursEnds(core.db_path, U, None, usual_end=CFG.work_end).until() is None
    assert OwnHoursEnds(tmp_path / "none.db", U, None, usual_end=CFG.work_end).get(0) is None
