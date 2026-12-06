"""Owner, 2026-12-06 ("when I move a training because of plans, I want it to remind me the last day I can do it before I would get a not clean
day and that works for other things making that day not clean as well"; chose "Bot picks the day, names it"): whatever moves says the day it
lands on, and a make-up day brings one reminder before its deadline. Fake Chaster, no network."""

from __future__ import annotations

import pathlib
import tempfile
from datetime import date, datetime, timedelta, timezone

from obedience.service import MOVED_REMIND_BEFORE, PLANS_DONE_TRAINING, moved_line
from tests.obedience.test_obedience import U, World
from tests.training.test_training import _his_plan

DAY = date(2026, 12, 5)


class Plan:
    """The training plan's two reads, as the obedience tasks see them."""
    def __init__(self, landing=date(2026, 12, 7), origin=None):
        self.landing, self.origin = landing, origin

    def next_makeup_day(self, origin, after):
        return self.landing

    def makeup_origin(self, day):
        return self.origin


def insert(w, *, key="training:upper", status="assigned", day=DAY, deadline=None, planned=None):
    deadline = deadline or datetime(day.year, day.month, day.day, 20, 30, tzinfo=timezone.utc)
    planned = planned or datetime(day.year, day.month, day.day, 13, 0, tzinfo=timezone.utc)
    with w.core.raw_connection() as conn:
        conn.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, deadline, details, slot) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)", ("t1", U, day.isoformat(), key, "Workout done: Upper. Photo.",
                                                                planned.isoformat(), status, planned.isoformat(), deadline.isoformat(), "**Upper**"))
        conn.commit()
    return deadline


def dms(w, like):
    with w.core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE ?", (like,))]


class TestTheForecast:
    def test_the_day_a_workout_moved_for_plans_lands_on(self) -> None:
        outcomes = {"2026-12-04": {"status": "passed", "outcome": "verified"}}
        p = _his_plan(pathlib.Path(tempfile.mkdtemp()), outcomes)
        p.day_task(date(2026, 12, 4))
        p.day_task(DAY)
        outcomes[DAY.isoformat()] = {"status": "cancelled", "outcome": "plans"}
        assert p.next_makeup_day(DAY.isoformat(), DAY) == date(2026, 12, 7)                   # Monday
        p.day_task(date(2026, 12, 7))
        outcomes["2026-12-07"] = {"status": "cancelled", "outcome": "plans"}
        assert p.makeup_origin(date(2026, 12, 7)) == DAY.isoformat()
        assert p.next_makeup_day(DAY.isoformat(), date(2026, 12, 7)) == date(2026, 12, 10)    # plans again: Thursday
        p.day_task(date(2026, 12, 10))
        outcomes["2026-12-10"] = {"status": "cancelled", "outcome": "plans"}
        assert p.next_makeup_day(DAY.isoformat(), date(2026, 12, 10)) is None                 # Saturday's own upper day comes first

    def test_the_lines(self) -> None:
        assert "lands on Monday 7 Dec" in moved_line(date(2026, 12, 7)) and "not clean" in moved_line(date(2026, 12, 7))
        assert "next free day within the week" in moved_line(None)
        assert "comes back once" in moved_line(None, erotic=True)


class TestPlans:
    def test_plans_on_a_workout_name_the_day(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan()
        insert(w)
        reply = w.tasks.press(user_id=U, row_id="t1", action="plans", now=datetime(2026, 12, 5, 14, tzinfo=timezone.utc))
        assert reply.startswith(PLANS_DONE_TRAINING) and "lands on Monday 7 Dec" in reply

    def test_a_workout_that_lost_its_time_to_an_exemption_says_so(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan()
        insert(w)
        w.tasks._tell_moved(w.row(), "your exemption covered it", datetime(2026, 12, 5, 21, tzinfo=timezone.utc))
        [text] = dms(w, "obedience:moved:%")
        assert "couldn't happen (your exemption covered it): no consequence" in text and "Monday 7 Dec" in text

    def test_an_optional_short_session_says_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan()
        insert(w, key="training:short:upper_short")
        w.tasks._tell_moved(w.row(), "no free time was left", datetime(2026, 12, 5, 21, tzinfo=timezone.utc))
        assert dms(w, "obedience:moved:%") == []


class TestTheReminder:
    def test_once_a_few_hours_before_the_make_ups_deadline(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan(origin="2026-12-04")
        deadline = insert(w, day=date(2026, 12, 7))
        w.tasks._remind_moved(deadline - MOVED_REMIND_BEFORE - timedelta(minutes=5))
        assert dms(w, "obedience:moved_remind:%") == []
        w.tasks._remind_moved(deadline - timedelta(hours=2))
        w.tasks._remind_moved(deadline - timedelta(hours=1))
        [text] = dms(w, "obedience:moved_remind:%")
        assert "moved from Friday 4 Dec" in text and "due by 20:30" in text and "makes today not clean" in text

    def test_a_regular_session_gets_none(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan(origin=None)
        deadline = insert(w, day=date(2026, 12, 7))
        w.tasks._remind_moved(deadline - timedelta(hours=2))
        assert dms(w, "obedience:moved_remind:%") == []

    def test_not_right_after_it_went_out(self, tmp_path) -> None:
        w = World(tmp_path)
        w.tasks.training = Plan(origin="2026-12-04")
        deadline = insert(w, day=date(2026, 12, 7), planned=datetime(2026, 12, 7, 18, 30, tzinfo=timezone.utc))
        w.tasks._remind_moved(deadline - timedelta(hours=1, minutes=30))
        assert dms(w, "obedience:moved_remind:%") == []
