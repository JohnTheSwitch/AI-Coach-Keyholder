"""D116 (owner, 2026-12-05, "On for me too"): milestone cards for days in the lock and tasks done; each wearer can switch them off."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from milestones.service import LOCK_DAYS, TASKS_DONE, Milestones
from system.milestones_wiring import lock_days_from
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)


def _sent(core):  # noqa: F811
    with core.transaction() as tx:
        return [(r["kind"], r["dedupe_key"], r["text"], r["embed_json"]) for r in tx.fetch_all("SELECT * FROM notifications ORDER BY created_at")]


def test_the_highest_lock_milestone_once_per_lock(core) -> None:  # noqa: F811
    days = {"v": 7.1}
    m = Milestones(core, user_id="u", lock_days=lambda now: ("lockA", days["v"]), tasks_done=lambda: 3, on=lambda: True)
    assert m.tick(NOW) == ["milestone:lock:lockA:7"]
    assert m.tick(NOW + timedelta(hours=1)) == []                                  # once
    days["v"] = 31.0                                                                # after a long downtime: only 30, never 14 too
    assert m.tick(NOW + timedelta(days=24)) == ["milestone:lock:lockA:30"]
    kind, _key, text, embed = _sent(core)[-1]
    card = json.loads(embed)["card"]
    assert kind == "milestone" and "A month in this lock" in text and card["type"] == "milestone" and card["number"] == "30"
    m2 = Milestones(core, user_id="u", lock_days=lambda now: ("lockB", 7.5), tasks_done=None, on=lambda: True)
    assert m2.tick(NOW) == ["milestone:lock:lockB:7"]                                # a new lock has its own milestones


def test_tasks_done_and_the_switch(core) -> None:  # noqa: F811
    on = {"v": False}
    count = {"v": 26}
    m = Milestones(core, user_id="u", lock_days=None, tasks_done=lambda: count["v"], on=lambda: on["v"])
    assert m.tick(NOW) == []                                                         # switched off: nothing
    on["v"] = True
    assert m.tick(NOW) == ["milestone:tasks:25"]
    count["v"] = 49
    assert m.tick(NOW) == []
    assert LOCK_DAYS == (7, 14, 30, 60, 100) and TASKS_DONE == (10, 25, 50)


def test_nothing_while_unlocked_or_before_the_first_lock_search() -> None:
    class Lock:
        def __init__(self, unlocked, current):
            self.unlocked, self._current = unlocked, current

        def known_unlocked(self, now=None):
            return self.unlocked

        def current(self, now=None):
            return self._current

    first = {"L1": NOW - timedelta(days=8)}
    assert lock_days_from(Lock(True, None), first.get)(NOW) is None
    assert lock_days_from(Lock(False, None), first.get)(NOW) is None                 # no lock known yet
    lock_id, days = lock_days_from(Lock(False, "L1"), first.get)(NOW)
    assert lock_id == "L1" and round(days) == 8


def test_the_card_is_drawn_and_the_switch_exists() -> None:
    from features.service import FEATURES
    from visuals.cards import render
    from visuals.style import KIND_STYLE
    png = render({"type": "milestone", "number": "7", "unit": "DAYS LOCKED", "line": "A week in this lock. Keep going."})
    assert png and png[:4] == b"\x89PNG"
    assert "milestones" in FEATURES and KIND_STYLE["milestone"].color == "gold"
