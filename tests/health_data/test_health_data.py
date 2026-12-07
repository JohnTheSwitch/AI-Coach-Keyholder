"""Sleep nights (owner, 2026-12-01 "Sleep-aware days", 2026-12-03 the Sleep Score screenshot). D141 (2026-12-07): the Apple Health export
and its receiver are removed; the screenshot is the only source, and the export's old nights keep their computed score."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from health_data.service import HealthData, get_sleep_nights, get_sleep_score
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
PRAGUE = timezone(timedelta(hours=1))


def _local(dt: datetime) -> date:
    return dt.astimezone(PRAGUE).date()


def _wall(dt: datetime) -> datetime:
    return dt.astimezone(PRAGUE)


def test_apple_score_entered_by_claude_is_the_nights_score(core) -> None:  # noqa: F811
    """Owner, 2026-12-03: Claude enters Apple's Sleep Score from his screenshot (sleep-score-record)."""
    from system.claude_ops_wiring import build_claude_ops
    h = HealthData(core, user_id="u", local_date=_local)
    ops = build_claude_ops(core, owner_user_id="u", health=h)
    handler = ops._handlers["sleep-score-record"] if hasattr(ops, "_handlers") else None
    h.record_apple_score(date(2026, 12, 4), 76, asleep_hours=6.73, sleep_start=datetime(2026, 12, 3, 21, 23, tzinfo=timezone.utc), now=NOW)
    assert get_sleep_score(core, "u", "2026-12-04", _wall) == 76 and h.get_sleep_hours(date(2026, 12, 4)) == 6.73
    with pytest.raises(ValueError):
        h.record_apple_score(date(2026, 12, 5), 101, asleep_hours=None, sleep_start=None, now=NOW)
    if handler is not None:
        assert "76" not in handler({"night_date": "2026-12-06", "score": "88", "asleep_hours": "-", "sleep_start": "-"}, "r", NOW)
        assert get_sleep_score(core, "u", "2026-12-06", _wall) == 88


def test_a_short_night_comes_from_the_screenshots_hours(core) -> None:  # noqa: F811
    h = HealthData(core, user_id="u", local_date=_local)
    h.record_apple_score(date(2026, 12, 4), 55, asleep_hours=5.5, sleep_start=None, now=NOW)
    h.record_apple_score(date(2026, 12, 5), 82, asleep_hours=7.2, sleep_start=None, now=NOW)
    h.record_apple_score(date(2026, 12, 6), 70, asleep_hours=None, sleep_start=None, now=NOW)
    assert h.short_night(date(2026, 12, 4)) and not h.short_night(date(2026, 12, 5))
    assert not h.short_night(date(2026, 12, 6)) and not h.short_night(date(2026, 12, 7))        # unknown is never short


def test_an_old_export_night_keeps_its_computed_score(core) -> None:  # noqa: F811
    """The export's nights of 1-5 Dec have no Apple score: they are still scored (duration, interruptions) for the review's chart."""
    with core.transaction() as tx:
        tx.execute("INSERT INTO health_sleep (user_id, night_date, asleep_hours, awake_hours, source, received_at) "
                   "VALUES ('u', '2026-12-02', 8.0, 0.1, 'Apple Watch', '2026-12-02T06:00:00Z')")
    nights = get_sleep_nights(core, "u", "2026-12-01", "2026-12-07", _wall)
    assert nights == [{"night_date": "2026-12-02", "asleep_hours": 8.0, "score": 100}]
