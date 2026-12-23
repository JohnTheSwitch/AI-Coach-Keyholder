"""D250 (owner, 2026-12-20, idea 15): one summary at 21:00; routine notices without a deadline or a button wait for it."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from evening_summary.service import FOLD_DELAY, EveningSummary, fold_until
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import apply_transition
from notifications.queue import enqueue_in_transaction, set_deferral
from tests.migrated import apply_all_migrations

ZONE = ZoneInfo("Europe/Prague")
ME = "u-owner"
NOON = datetime(2026, 12, 20, 11, 0, tzinfo=timezone.utc)          # 12:00 there
NINE_PM = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)       # 21:00 there


@pytest.fixture
def fx(tmp_path):
    core = CoreDatabase(tmp_path / "s.db")
    apply_all_migrations(core)
    set_deferral(fold_until(ZONE, user_id=ME))
    summary = EveningSummary(
        core, user_id=ME, zone=ZONE, clock_text=lambda dt: dt.astimezone(ZONE).strftime("%H:%M"),
        effects=lambda a, b: [{"cause_text": "Relocked on time", "effect_text": "Hygiene Trust rising"},
                              {"cause_text": "Orgasm while caged confirmed", "effect_text": "Warning"},
                              {"cause_text": "Orgasm while caged confirmed", "effect_text": "+20 lines"}],
        lines_owed=lambda: {"owed": 140, "sets": [1, 2, 3, 4]},
        today_tasks=lambda d: [{"task": "Upper body", "state": "not done yet", "due": "23:00"}, {"task": "Kneel", "state": "done"}],
        opening=lambda now: None, planned=lambda d: "legs_b")
    yield core, summary
    set_deferral(None)


def enqueue(core, kind, at, **kw):
    apply_transition(core, write=lambda tx, _s: enqueue_in_transaction(tx, user_id=kw.pop("user", ME), kind=kind, dedupe_key=f"{kind}:{at}",
                                                                       text=f"{kind} notice", now=at, **kw))


def rows(core):
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT kind, text, next_attempt_at, immediate FROM notifications ORDER BY created_at, rowid")]


def test_routine_notices_wait_for_the_evening_and_others_go_at_once(fx) -> None:
    core, _ = fx
    enqueue(core, "penalty_window", NOON)
    enqueue(core, "penalty_window", NOON + timedelta(minutes=1), user="someone-else")
    enqueue(core, "lines", NOON + timedelta(minutes=2))
    enqueue(core, "supervision", NOON + timedelta(minutes=3), immediate=True)
    enqueue(core, "milestone", NINE_PM + timedelta(minutes=30))
    due = [r["next_attempt_at"] for r in rows(core)]
    assert due[0].startswith((NINE_PM + FOLD_DELAY).isoformat()[:16])
    assert due[1].startswith(NOON.isoformat()[:16].replace("11:00", "11:01")) and due[2].startswith("2026-12-20T11:02")
    assert due[3].startswith("2026-12-20T11:03") and due[4].startswith("2026-12-20T20:30")


def test_the_summary_says_the_day_and_takes_in_what_waited(fx) -> None:
    core, summary = fx
    enqueue(core, "penalty_window", NOON)
    enqueue(core, "effects_small", NOON + timedelta(minutes=1))
    assert summary.tick(NINE_PM - timedelta(minutes=1)) is False
    assert summary.tick(NINE_PM) is True and summary.tick(NINE_PM + timedelta(minutes=5)) is False      # once a day
    [sent] = rows(core)
    assert sent["kind"] == "evening_summary" and sent["immediate"] == 1
    text = sent["text"]
    assert text.startswith("**Sun 20 Dec**")
    assert "\u2022 Orgasm while caged confirmed \u2192 Warning \u00b7 +20 lines" in text and "\u2022 Relocked on time \u2192 Hygiene Trust rising" in text
    assert "\u2022 Upper body (due 23:00)" in text and "Kneel" not in text and "\u2022 140 lines owed (4 sets)" in text
    assert "**Tomorrow**\n\u2022 training: Legs B" in text
    assert "**Also today**\n\u2022 penalty_window notice" in text and "effects_small notice" not in text


def test_an_unanswered_alone_question_is_named_as_open(fx) -> None:
    core, summary = fx
    summary._tasks = lambda d: [{"task": "chosen when he says he is alone", "state": "waiting", "asking": True}]
    assert summary.tick(NINE_PM) is True
    assert "answer \"Are you alone right now?\" before midnight" in rows(core)[0]["text"]


def test_a_part_that_cannot_be_read_is_left_out(fx) -> None:
    core, summary = fx
    summary._lines = lambda: 1 / 0
    summary._planned = lambda d: None
    assert summary.tick(NINE_PM) is True
    text = rows(core)[0]["text"]
    assert "lines owed" not in text and "Tomorrow" not in text and "Upper body" in text
