"""D136 (owner, 2026-12-06: "from now on Tuesdays no obedience tasks, because I wouldn't have time for that"): no daily task is planned on a
task-free weekday; the other days are as before. Set for the owner only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.obedience.test_obedience import World

TUESDAY = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).parent.parent.parent


def _count(w) -> int:
    with w.core.transaction() as tx:
        return tx.fetch_one("SELECT COUNT(*) AS n FROM obedience_tasks")["n"]


def test_no_task_is_planned_on_tuesday(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.task_free_weekdays = frozenset({1})
    for hour in range(0, 14):
        w.tasks._plan(TUESDAY + timedelta(hours=hour))
    assert _count(w) == 0


def test_wednesday_is_as_before(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.task_free_weekdays = frozenset({1})
    w.tasks._plan(TUESDAY + timedelta(days=1))
    assert _count(w) == 1 and w.row()["local_date"] == "2026-12-09"


def test_nobody_else_gets_it_by_default(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks._plan(TUESDAY)
    assert _count(w) == 1


def test_the_wiring_sets_it_for_the_owner_only() -> None:
    text = (ROOT / "system" / "obedience_wiring.py").read_text(encoding="utf-8")
    assert "if training_plan is None:\n        tasks.task_free_weekdays = frozenset({1})" in text.replace("\r\n", "\n")
