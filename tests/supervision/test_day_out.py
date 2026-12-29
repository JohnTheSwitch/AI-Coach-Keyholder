"""D315 (owner, 2026-12-29): on a day they said beforehand they would be out, check-ins wait until they're back. Invented wording."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from supervision.checkins import MORNING_SLOT
from supervision.day_out import DaysOut, out_on, says_home
from tests.supervision.test_checkins import MON, U, Env, local

TUE = MON + timedelta(days=1)
MORNING, EVENING, NIGHT = (datetime(2026, 11, 16, h, 30) for h in (8, 21, 1))          # a Monday
TOMORROW = "Tomorrow I won't be home until late, my aunt is moving house."


@pytest.mark.parametrize("text, sent, day", [
    (TOMORROW, EVENING, date(2026, 11, 17)), (TOMORROW, NIGHT, date(2026, 11, 16)), ("I'll be out all day today, Miss", MORNING, date(2026, 11, 16)),
    ("Tomorrow is a long shift and then the cinema before coming back home!", MORNING, date(2026, 11, 17)),
    ("I'm out with friends tonight", MORNING, date(2026, 11, 16)), ("I'll be away on Saturday", MORNING, date(2026, 11, 21)),
    ("I won't have my phone tomorrow", EVENING, date(2026, 11, 17)), ("We're out of town tomorrow", EVENING, date(2026, 11, 17)),
    ("I'll wash the car and then head to a dinner with my cousins!", MORNING, date(2026, 11, 16)), ("I'm going to lunch with a friend", MORNING, date(2026, 11, 16)),
    ("I'm off to my sister's birthday", MORNING, date(2026, 11, 16)), ("We're going to the cinema on Friday", MORNING, date(2026, 11, 20)),
    ("Tomorrow I'm going out for dinner with my parents", MORNING, date(2026, 11, 17))])
def test_a_day_out_is_read(text, sent, day) -> None:
    assert out_on(text, sent) == day


@pytest.mark.parametrize("text", [
    "I'm out of lube today", "I'll work out today", "I was out all day today", "Will you be away tomorrow?", "I'm not going out today", "Maybe I'll be out tomorrow",
    "I'm working from home today", "I'm staying home tomorrow", "I'm home alone all day today", "Can I be let out today?", "I got back home late today", "Good morning",
    "I'll go to lunch now", "I'm going to make dinner with my brother", "I'll get to work after lunch", "I'm looking forward to a party", "I'm going to lunch at home",
    "Maybe I'll go to a party", "I was going to a party", "I'm going to the gym", "I'll be ready for dinner"])
def test_other_talk_is_no_day_out(text) -> None:
    assert out_on(text, MORNING) is None


@pytest.mark.parametrize("text, home", [
    ("I'm home!", True), ("Hey, I just got back from the lake", True), ("Finally home, what a day", True), ("Back now", True), ("I'm back", True),
    ("I'm home alone all day tomorrow", False), ("I'll write when I'm home", False), ("I'm not home yet", False), ("Having fun at the lake", False),
    ("I'm home at 9", False), ("Are you back?", False)])
def test_home_again(text, home) -> None:
    assert says_home(text) is home


@pytest.fixture
def e(tmp_path):
    env = Env(tmp_path, score=0.75)                    # one check-in, in the evening
    env.svc.days_out = DaysOut(env.core, U)
    return env


def told(e):
    with e.core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'check_in:%' ORDER BY rowid")]


def test_nothing_is_asked_while_out_and_nothing_missed(e) -> None:
    e.svc.on_user_message(U, TOMORROW, local(MON, 21))
    e.svc.on_user_message(U, TOMORROW, local(MON, 21, 5))
    for hour in (9, 17, 19, 20, 21):
        e.svc.tick(local(TUE, hour, 59))
    e.svc.tick(local(TUE + timedelta(days=1), 9))
    day = [r for r in e.rows() if r["local_date"] == TUE.isoformat()]
    assert [r["status"] for r in day] == ["skipped"] and e.sender.sent == [] and not e.events("check_in.missed")
    assert len(told(e)) == 1 and "out tomorrow" in told(e)[0]


def test_once_home_the_check_in_comes(e) -> None:
    e.svc.on_user_message(U, "I'll be out today until this evening", local(TUE, 9))
    e.svc.tick(local(TUE, 9, 5))
    due = e.first_due()
    e.svc.tick(due + timedelta(minutes=1))
    assert e.sender.sent == []
    e.svc.on_user_message(U, "I'm home!", due + timedelta(minutes=5))
    e.svc.tick(due + timedelta(minutes=6))
    assert len(e.sender.sent) == 1 and e.statuses() == ["sent"]
    e.svc.tick(due + timedelta(hours=3))
    assert e.statuses() == ["missed"]                                  # asked when they were back: it counts as always


def test_said_after_the_question_it_changes_nothing(e) -> None:
    e.svc.tick(local(TUE, 9))
    due = e.first_due()
    e.svc.tick(due + timedelta(seconds=30))
    e.svc.days_out.tell(TUE, due + timedelta(minutes=20))
    e.svc.tick(due + timedelta(hours=2))
    assert e.statuses() == ["missed"]


def test_a_morning_report_asked_on_the_day_out_is_no_miss(e) -> None:
    e.svc.days_out.tell(TUE, local(MON, 21))
    e.svc.morning_on = True
    for hour in (7, 8, 10, 13, 14):
        e.svc.tick(local(TUE, hour, 5))
    assert [r["status"] for r in e.rows() if r["slot_index"] == MORNING_SLOT] == ["skipped"] and not e.events("check_in.missed")


def test_a_plan_that_says_so_gets_one_answer(e) -> None:
    e.svc.morning_on = True
    e.svc.on_user_message(U, "Tomorrow I'll help my aunt move and I won't be home until late.", local(MON, 21))
    assert len(told(e)) == 1 and "morning report is in" in told(e)[0] and "until you're back" in told(e)[0]


def test_never_for_the_owner(tmp_path) -> None:
    e = Env(tmp_path, score=0.75)
    e.svc.on_user_message(U, TOMORROW, local(MON, 21))
    with e.core.transaction() as tx:
        assert tx.fetch_one("SELECT 1 FROM days_out") is None
