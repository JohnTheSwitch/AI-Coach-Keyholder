"""D148 (owner, 2026-12-08: "I am currently on streak 8 and would be eager to incorporate it into the system"; +0.05 a day, nothing lost on a
missed day, a reminder at 20:00)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from learning.duolingo import DUOLINGO_BONUS, DuolingoStreak, get_duolingo_done
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

PRAGUE = timezone(timedelta(hours=1))
NOW = datetime(2026, 12, 8, 20, 30, tzinfo=timezone.utc)          # 21:30 in Prague


def _today(dt: datetime) -> date:
    return dt.astimezone(PRAGUE).date()


def _duo(core, reading):  # noqa: F811
    read = (lambda _img: json.dumps(reading)) if not callable(reading) else reading
    return DuolingoStreak(core, user_id="u", read=read, today=_today, local=lambda at: at.astimezone(PRAGUE))


def _seen(streak, lit=True):
    return {"is_duolingo": True, "streak": streak, "flame_lit": lit}


def test_a_day_counts_once_and_earns_the_bonus(core) -> None:  # noqa: F811
    out = _duo(core, _seen(8)).handle("u", (b"png",), NOW)
    assert "streak 8" in out and "+0.05" in out and get_duolingo_done(core, "u", "2026-12-08")
    assert "already have today's" in _duo(core, _seen(9)).handle("u", (b"png",), NOW)
    assert DUOLINGO_BONUS == Decimal("0.05")


def test_the_streak_must_be_new(core) -> None:  # noqa: F811
    _duo(core, _seen(8)).handle("u", (b"png",), NOW)
    tomorrow = NOW + timedelta(days=1)
    assert "last one I counted was 8" in _duo(core, _seen(8)).handle("u", (b"png",), tomorrow)        # yesterday's picture again
    assert "last one I counted was 8" in _duo(core, _seen(11)).handle("u", (b"png",), tomorrow)       # more days than have passed
    assert "streak 9" in _duo(core, _seen(9)).handle("u", (b"png",), tomorrow)
    later = NOW + timedelta(days=4)                                                                       # a gap: it restarted
    assert "streak 1" in _duo(core, _seen(1)).handle("u", (b"png",), later)


def test_a_freeze_day_adds_nothing_but_is_fine(core) -> None:  # noqa: F811
    _duo(core, _seen(8)).handle("u", (b"png",), NOW)
    assert "streak 9" in _duo(core, _seen(9)).handle("u", (b"png",), NOW + timedelta(days=2))


def test_what_does_not_count(core) -> None:  # noqa: F811
    assert "still grey" in _duo(core, _seen(8, lit=False)).handle("u", (b"png",), NOW)
    assert "can't read your streak" in _duo(core, _seen(None)).handle("u", (b"png",), NOW)
    assert _duo(core, {"is_duolingo": False, "streak": None, "flame_lit": None}).handle("u", (b"png",), NOW) is None   # another picture
    assert _duo(core, _seen(8)).handle("someone else", (b"png",), NOW) is None
    def broken(_img):
        raise RuntimeError("model down")
    assert "couldn't read" in _duo(core, broken).handle("u", (b"png",), NOW)
    assert not get_duolingo_done(core, "u", "2026-12-08")


def test_the_reminder_at_20_once_and_taken_back(core) -> None:  # noqa: F811
    def waiting():
        with core.transaction() as tx:
            return [r["dedupe_key"] for r in tx.fetch_all("SELECT dedupe_key FROM notifications WHERE status = 'pending'")]
    duo = _duo(core, _seen(8))
    assert duo.remind_tick(datetime(2026, 12, 8, 18, 59, tzinfo=timezone.utc)) is False                 # 19:59 local
    duo.resting = lambda now: True
    assert duo.remind_tick(datetime(2026, 12, 8, 19, 0, tzinfo=timezone.utc)) is False and waiting() == []        # D291: a health break
    duo.resting = lambda now: False
    assert duo.remind_tick(datetime(2026, 12, 8, 19, 0, tzinfo=timezone.utc)) is True                   # 20:00 local
    assert duo.remind_tick(NOW) is False and waiting() == ["duolingo:remind:2026-12-08"]
    duo.handle("u", (b"png",), NOW)
    assert waiting() == []                                                                               # the screenshot came first
    assert duo.remind_tick(NOW + timedelta(hours=1)) is False                                           # done today: no reminder
    duo.remind_tick(datetime(2026, 12, 9, 19, 0, tzinfo=timezone.utc))
    assert waiting() == ["duolingo:remind:2026-12-09"]
    duo.remind_tick(datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc))                                  # the next morning
    assert waiting() == []                                                                               # yesterday's is never sent


def test_the_evening_evaluation_adds_it_unscaled() -> None:
    from system.daily_evaluation import DayFacts
    base = dict(goals_assigned=0, goals_met=0, check_ins_due=0, check_ins_ok=0, violations=0)
    assert DayFacts(**base, learning=DUOLINGO_BONUS, caged=Decimal("0.5")).training_bonus == DUOLINGO_BONUS


def test_the_switch_off_means_no_reading_and_no_reminder(core) -> None:  # noqa: F811
    """D150: other wearers have a `duolingo` switch (off at the start); the owner's is on unless he switches it off."""
    on = [True]
    duo = DuolingoStreak(core, user_id="u", read=lambda _img: json.dumps(_seen(8)), today=_today, local=lambda at: at.astimezone(PRAGUE),
                         enabled=lambda: on[0])
    assert duo.remind_tick(NOW)                                                  # queued while on
    on[0] = False
    assert duo.handle("u", (b"png",), NOW) is None                               # handled as an ordinary message
    assert not duo.remind_tick(NOW + timedelta(minutes=10))
    with core.transaction() as tx:
        assert tx.fetch_one("SELECT COUNT(*) AS n FROM notifications WHERE kind = 'duolingo' AND status = 'pending'")["n"] == 0


def test_duolingo_is_a_switch_that_new_wearers_start_with_off() -> None:
    from features.service import FEATURES
    from system.tenant_factory import TenantFactory
    assert "duolingo" in FEATURES and "duolingo" in TenantFactory.SEEDED_OFF
