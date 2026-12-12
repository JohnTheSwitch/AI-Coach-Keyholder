"""D188 (owner, 2026-12-12): the keyholder writes first once a day, in the wearer's free time. Invented wearer and texts; no model, no network."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from schedule_windows.windows import WindowConfig
from system.conversation_starter import BEFORE_QUIET_HOURS, QUIET_BEFORE, TRIES_PER_DAY, ConversationStarter
from tests.lines.test_lines import core

U = "wearer"
NY = ZoneInfo("America/New_York")
CFG = WindowConfig(tz=NY, quiet_start=time(22, 0), quiet_end=time(7, 0), work_start=time(9, 0), work_end=time(17, 0), holiday_country=None)
FRI = date(2026, 12, 11)


def at(day, hh, mm=0):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=NY).astimezone(timezone.utc)


class World:
    def __init__(self, tmp_path, answer="How did the bread turn out?") -> None:
        self.core, self.asked, self.answer, self.on, self.away = core(tmp_path), [], answer, True, False
        self.starter = ConversationStarter(self.core, user_id=U, window_config=CFG, write_first=self._write, enabled=lambda: self.on, paused=lambda now: self.away)

    def _write(self, now):
        self.asked.append(now)
        return self.answer

    def sent(self):
        with self.core.transaction() as tx:
            return [(r["kind"], r["text"]) for r in tx.fetch_all("SELECT kind, text FROM notifications ORDER BY created_at")]

    def said(self, when, role="user"):
        with self.core.transaction() as tx:
            tx.execute("INSERT INTO conversation_messages (created_at, role, content) VALUES (?, ?, 'x')", (when.isoformat(), role))


def test_once_a_day_after_its_moment(tmp_path) -> None:
    w = World(tmp_path)
    target = w.starter.target(FRI)
    assert at(FRI, 7) <= target < at(FRI, 8) and w.starter.target(FRI) == target
    assert not w.starter.tick(target - timedelta(minutes=1))
    assert w.starter.tick(target) and w.sent() == [("conversation", "How did the bread turn out?")]
    assert not w.starter.tick(target + timedelta(hours=1)) and not w.starter.tick(at(FRI, 18)) and len(w.asked) == 1


def test_never_in_work_time_quiet_hours_or_right_before_bed(tmp_path) -> None:
    w = World(tmp_path)
    for when in (at(FRI, 10), at(FRI, 16, 59), at(FRI, 6, 59), at(FRI, 22, 30), at(FRI, 22) - BEFORE_QUIET_HOURS + timedelta(minutes=1)):
        assert not w.starter.tick(when)
    assert w.asked == [] and w.starter.tick(at(FRI, 17, 30))                  # the bot was off in the morning: after work instead
    sat = date(2026, 12, 12)
    assert w.starter.tick(max(w.starter.target(sat), at(sat, 11)))           # the weekend is free time


def test_not_while_they_talk_wait_for_an_answer_or_are_away(tmp_path) -> None:
    w = World(tmp_path)
    when = at(FRI, 17, 30)
    w.said(when - QUIET_BEFORE + timedelta(minutes=5))
    assert not w.starter.tick(when)
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO check_ins (id, user_id, local_date, slot_index, level, due_at, status, created_at, updated_at) "
                   "VALUES ('c', ?, '2026-12-11', 0, 1, ?, 'sent', ?, ?)", (U, when.isoformat(), when.isoformat(), when.isoformat()))
    later = when + QUIET_BEFORE
    assert not w.starter.tick(later)
    with w.core.transaction() as tx:
        tx.execute("UPDATE check_ins SET status = 'answered'")
    w.away = True
    assert not w.starter.tick(later)
    w.away, w.on = False, False
    assert not w.starter.tick(later)
    w.on = True
    assert w.starter.tick(later) and w.asked == [later]


def test_a_model_that_fails_is_tried_three_times_a_day(tmp_path) -> None:
    w = World(tmp_path, answer=None)
    for minute in range(10):
        w.starter.tick(at(FRI, 17, 30 + minute))
    assert len(w.asked) == TRIES_PER_DAY and w.sent() == []
