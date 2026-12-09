"""D137 (owner, 2026-12-06: "I would add 2 optional ones: for Mondays and Thursdays"; chose "Binding once accepted" and "Like a daily task"):
an optional erotic task in its own slot on those days. Skip, or no answer by midnight, costs nothing; once he answers whether he is alone it
runs and counts like any task."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from obedience.service import OPTIONAL_ASK, OPTIONAL_SLOT
from tests.obedience.test_obedience import U, World

MONDAY = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).parent.parent.parent


def world(tmp_path):
    w = World(tmp_path)
    w.tasks.optional_weekdays = frozenset({0, 3})
    w.tasks.task_free_weekdays = frozenset({1})
    return w


def optional_row(w):
    with w.core.transaction() as tx:
        row = tx.fetch_one("SELECT * FROM obedience_tasks WHERE slot = ?", (OPTIONAL_SLOT,))
    return None if row is None else dict(row)


def asked(w):
    row = optional_row(w)
    at = datetime.fromisoformat(row["planned_at"].replace("Z", "+00:00"))
    w.tasks._start(row, at)
    return optional_row(w), at


def test_monday_and_thursday_get_one_beside_the_days_own_task(tmp_path) -> None:
    w = world(tmp_path)
    w.tasks._plan(MONDAY)
    w.tasks._plan_optional(MONDAY)
    w.tasks._plan_optional(MONDAY + timedelta(hours=1))                    # once a day
    with w.core.transaction() as tx:
        slots = sorted(r["slot"] for r in tx.fetch_all("SELECT slot FROM obedience_tasks WHERE local_date = '2026-12-07'"))
    assert slots == [0, OPTIONAL_SLOT]
    w2 = world(tmp_path / "thu")
    w2.tasks._plan_optional(MONDAY + timedelta(days=3))
    assert optional_row(w2) is not None


def test_no_optional_task_on_other_days(tmp_path) -> None:
    w = world(tmp_path)
    for days in (1, 2, 4, 5, 6):
        w.tasks._plan_optional(MONDAY + timedelta(days=days))
    assert optional_row(w) is None


def test_the_question_says_it_is_optional_and_offers_skip(tmp_path) -> None:
    w = world(tmp_path)
    w.tasks._plan_optional(MONDAY)
    row, _ = asked(w)
    assert row["status"] == "asking"
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'obedience:ask:%'")
    assert note["text"] == OPTIONAL_ASK and "Skip" in [a["label"] for a in json.loads(note["actions_json"])]


def test_skip_costs_nothing(tmp_path) -> None:
    w = world(tmp_path)
    w.tasks._plan_optional(MONDAY)
    row, at = asked(w)
    assert w.tasks.press(user_id=U, row_id=row["id"], action="skip", now=at) == "Skipped. No consequence."
    row = optional_row(w)
    assert (row["status"], row["outcome"]) == ("skipped", "optional_declined") and w.failures == []


def test_no_answer_by_midnight_costs_nothing(tmp_path) -> None:
    w = world(tmp_path)
    w.tasks._plan_optional(MONDAY)
    row, _ = asked(w)
    w.tasks._start(row, MONDAY + timedelta(days=1))
    row = optional_row(w)
    assert (row["status"], row["outcome"]) == ("skipped", "optional_not_taken") and w.failures == []


def test_once_taken_it_is_binding_and_erotic(tmp_path) -> None:
    w = world(tmp_path)
    w.tasks._plan_optional(MONDAY)
    row, at = asked(w)
    w.tasks.press(user_id=U, row_id=row["id"], action="alone", now=at)
    w.tasks._start(optional_row(w), at)
    row = optional_row(w)
    assert row["status"] == "assigned" and not row["catalog_key"].startswith(("workout", "training"))
    assert "counts like any task" in w.tasks.press(user_id=U, row_id=row["id"], action="skip", now=at)
    w.tasks.poll(at + timedelta(days=1))                                     # never sent: missed like any task
    assert optional_row(w)["status"] == "failed" and w.failures


def test_nobody_else_gets_it_and_the_wiring_sets_monday_and_thursday(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks._plan_optional(MONDAY)
    assert optional_row(w) is None
    text = (ROOT / "system" / "obedience_wiring.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert 'tasks.optional_weekdays = week_days_for(core.db_path, "optional")' in text       # D151: per wearer
    bot = (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8")
    assert '"optional": {0, 3}' in bot                                      # his Monday and Thursday, seeded on his install
