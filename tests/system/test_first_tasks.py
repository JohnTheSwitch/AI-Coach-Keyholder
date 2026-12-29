"""D315 (owner, 2026-12-29): a new wearer is asked once whether erotic tasks should start. Invented examples, no network, no model."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from system.wearer_everyday import FIRST_TASKS, NO_FIRST_TASKS
from tests.system.test_chaster_wearer_e2e import E2E
from tests.system.test_tenant_factory import NOW


@pytest.fixture
def rt(tmp_path):
    runtime = E2E(tmp_path).runtime
    runtime.wiring.check_ins.not_yet = lambda now: False
    runtime.wiring.known_unlocked = lambda now: False
    runtime.features.unavailable.pop("erotic_tasks", None)
    return runtime


def tick(rt, at=NOW):
    next(t for name, t in rt.extra_ticks if name == "first tasks")(at)


def cards(rt):
    with rt.core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT * FROM notifications WHERE dedupe_key = 'settings:first_tasks'")]


def press(rt, action):
    import json
    ident = next(a["action_id"] for a in json.loads(cards(rt)[0]["actions_json"]) if a["action_id"].startswith(f"wearer:{action}:"))
    return rt.everyday.press(user_id=rt.wearer_user_id, row_id=ident.split(":", 2)[2], action=action, now=NOW + timedelta(minutes=5))


def test_asked_once(rt) -> None:
    for minutes in (0, 1, 90):
        tick(rt, NOW + timedelta(minutes=minutes))
    assert [c["text"] for c in cards(rt)] == [FIRST_TASKS]


def test_not_before_a_lock_and_not_unlocked(rt) -> None:
    rt.wiring.check_ins.not_yet = lambda now: True
    tick(rt)
    rt.wiring.check_ins.not_yet, rt.wiring.known_unlocked = (lambda now: False), (lambda now: True)
    tick(rt)
    assert cards(rt) == []


def test_never_when_they_chose_already(rt) -> None:
    rt.features.set(rt.wearer_user_id, "erotic_tasks", True, NOW + timedelta(minutes=1))
    rt.features.set(rt.wearer_user_id, "erotic_tasks", False, NOW + timedelta(minutes=2))
    tick(rt, NOW + timedelta(minutes=3))
    assert cards(rt) == []


def test_a_yes_goes_on_to_the_photos_or_switches_them_on(rt) -> None:
    tick(rt)
    rt.everyday.photos = lambda: False
    press(rt, "meant_yes")
    assert rt.features.is_on(rt.wearer_user_id, "erotic_tasks")


def test_a_yes_asks_about_the_photos_first(rt) -> None:
    tick(rt)
    rt.everyday.photos = lambda: True
    said = press(rt, "meant_yes")
    assert "photo" in said.text and not rt.features.is_on(rt.wearer_user_id, "erotic_tasks")


def test_a_no_is_fine(rt) -> None:
    tick(rt)
    assert press(rt, "meant_no") == NO_FIRST_TASKS and not rt.features.is_on(rt.wearer_user_id, "erotic_tasks")
