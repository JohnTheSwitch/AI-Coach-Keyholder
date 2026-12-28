"""D312 (owner, 2026-12-28): a plan told the evening before or overnight is the next morning's report. Invented wording."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from supervision.checkins import MORNING_SLOT
from supervision.early_plan import plan_for
from tests.supervision.test_checkins import MON, U, Env, local

TUE = MON + timedelta(days=1)

EVENING, NIGHT, DAWN, NOON = (datetime(2026, 11, 16, h, 30) for h in (21, 1, 6, 14))
PLAN = "Just home! I'm painting my aunt's kitchen tomorrow, then dinner with friends."


@pytest.mark.parametrize("text, sent, day", [
    (PLAN, EVENING, date(2026, 11, 17)), ("Good night. Tomorrow I have a long shift and then swimming.", EVENING, date(2026, 11, 17)),
    ("Can't sleep. Tomorrow I'll clean the garage and call my bank.", NIGHT, date(2026, 11, 16)),
    ("Up early, today I'm driving to the lake with my brother", DAWN, date(2026, 11, 16))])
def test_a_plan_is_read_for_its_day(text, sent, day) -> None:
    assert plan_for(text, sent) == day


@pytest.mark.parametrize("text, sent", [
    ("Will you give me a task tomorrow, I'm bored now?", EVENING), ("I'll tell you about it tomorrow, Miss", EVENING), ("I don't know what I'll do tomorrow yet", EVENING),
    ("Today I'm tired, I went swimming with friends", EVENING), ("I'm seeing my aunt the day after tomorrow for lunch", EVENING), ("See you tomorrow", EVENING),
    ("Tomorrow I'll clean the garage and call my bank", NOON), ("Tomorrow I'll clean the garage and call my bank", DAWN)])
def test_other_talk_is_no_plan(text, sent) -> None:
    assert plan_for(text, sent) is None


@pytest.fixture
def e(tmp_path):
    env = Env(tmp_path, score=0.9)
    env.svc.morning_on = True
    return env


def morning(e):
    return [r for r in e.rows() if r["slot_index"] == MORNING_SLOT]


def asked(e):
    with e.core.transaction() as tx:
        return tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key LIKE 'check_in:morning:%'") is not None


def test_the_evenings_plan_is_the_next_report_and_nothing_is_asked(e) -> None:
    e.svc.on_user_message(U, PLAN, local(MON, 21))
    e.svc.on_user_message(U, PLAN, local(MON, 21, 5))
    for hour in (7, 8, 10, 13):
        e.svc.tick(local(TUE, hour, 5))
    assert [(r["local_date"], r["status"]) for r in morning(e)] == [(TUE.isoformat(), "answered")]
    assert not asked(e) and len(e.events("check_in.answered")) == 1 and not e.events("check_in.missed")


def test_one_sent_while_the_bot_was_off_counts_from_when_it_was_sent(e) -> None:
    e.svc.tick(local(TUE, 7, 5))                                    # planned already, not asked yet
    e.svc.on_user_message(U, PLAN, local(MON, 21))
    assert morning(e)[0]["status"] == "answered" and not asked(e)


def test_it_still_answers_an_open_check_in(tmp_path) -> None:
    from tests.supervision.test_checkins import sent_env
    e = sent_env(tmp_path)
    e = e[0] if isinstance(e, tuple) else e
    e.svc.morning_on = True
    row = next(r for r in e.rows() if r["status"] == "sent")
    from infrastructure.time_format import parse_iso
    at = parse_iso(row["sent_at"])
    e.svc._cfg.local(at)
    assert e.svc.on_user_message(U, PLAN, at) is not None
    assert next(r for r in e.rows() if r["id"] == row["id"])["status"] in ("responded", "sent")
