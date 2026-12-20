"""D252 (owner, 2026-12-20, idea 4 as a trial): a verified workout earns a tease session, started by his button within 48 hours."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from infrastructure.database import Database as CoreDatabase
from tease_rewards.service import VALID_FOR, TeaseRewards, get_open_rewards
from tests.migrated import apply_all_migrations

T0 = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)
ME = "u-owner"


class FakeToy:
    def __init__(self) -> None:
        self.started, self.done = [], None

    def start(self, minutes, mode, *, profile=None, base=0.5, on_problem=lambda t: None, on_done=lambda: None, on_started=lambda: None):
        if self.done is not None:
            return False
        self.started.append((minutes, mode, profile, base))
        self.done, self.problem = on_done, on_problem
        return True

    def stop(self):
        return True

    def pause(self):
        return True

    def resume(self):
        return True


@pytest.fixture
def fx(tmp_path):
    core = CoreDatabase(tmp_path / "t.db")
    apply_all_migrations(core)
    outcomes = {"2026-12-19": {"catalog_key": "training:upper", "status": "passed", "outcome": "verified"},
                "2026-12-20": {"catalog_key": "training:short:upper_short", "status": "passed", "outcome": "verified"},
                "2026-12-18": {"catalog_key": "training:legs_b", "status": "cancelled", "outcome": "plans"}}
    state = {"on": True, "blocked": False}
    toy = FakeToy()
    t = TeaseRewards(core, user_id=ME, outcomes=lambda a, b: {d: o for d, o in outcomes.items() if a <= d <= b}, today=lambda now: date(2026, 12, 20),
                     toy=toy, level=lambda: 0.6, on=lambda: state["on"], blocked=lambda now: state["blocked"])
    return core, t, toy, state


def notices(core):
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT text, actions_json FROM notifications ORDER BY created_at, text")]


def test_each_verified_session_earns_one_reward_once(fx) -> None:
    core, t, _toy, _s = fx
    assert t.tick(T0) == 2 and t.tick(T0 + timedelta(minutes=5)) == 0
    assert sorted(r["minutes"] for r in get_open_rewards(core, ME, T0)) == [10, 20]
    assert all("tease:start:" in n["actions_json"] for n in notices(core)) and "20-minute tease session" in notices(core)[1]["text"] + notices(core)[0]["text"]


def test_the_button_runs_the_tease_profile_at_his_level_and_only_once(fx) -> None:
    core, t, toy, _s = fx
    t.tick(T0)
    rid = get_open_rewards(core, ME, T0)[0]["id"]
    reply = t.press(user_id=ME, row_id=rid, action="start", now=T0)
    assert "tease session" in reply.text and toy.started == [(20.0, "alone", "tease", 0.6)]
    toy.done()
    assert t.press(user_id=ME, row_id=rid, action="start", now=T0) == "That session was already used."
    assert t.press(user_id="other", row_id=rid, action="start", now=T0) == "That button isn't for you."


def test_off_blocked_expired_and_unreachable(fx) -> None:
    core, t, toy, state = fx
    t.tick(T0)
    rid = get_open_rewards(core, ME, T0)[0]["id"]
    state["on"] = False
    assert t.press(user_id=ME, row_id=rid, action="start", now=T0) == "Tease rewards are switched off."
    state["on"], state["blocked"] = True, True
    assert "punishment" in t.press(user_id=ME, row_id=rid, action="start", now=T0)
    state["blocked"] = False
    t.press(user_id=ME, row_id=rid, action="start", now=T0)
    toy.problem("no toy")                                              # never reached: it stays his
    toy.done = None
    assert any(r["id"] == rid for r in get_open_rewards(core, ME, T0))
    t.tick(T0 + VALID_FOR + timedelta(minutes=1))
    assert get_open_rewards(core, ME, T0 + VALID_FOR + timedelta(minutes=1)) == []
    assert t.press(user_id=ME, row_id=rid, action="start", now=T0 + VALID_FOR + timedelta(minutes=2)) == "That one has expired."


def test_switched_off_earns_nothing_and_a_restart_closes_a_running_one(fx) -> None:
    core, t, toy, state = fx
    state["on"] = False
    assert t.tick(T0) == 0
    state["on"] = True
    t.tick(T0)
    rid = get_open_rewards(core, ME, T0)[0]["id"]
    t.press(user_id=ME, row_id=rid, action="start", now=T0)
    assert t.recover(T0 + timedelta(hours=1)) == 1
    assert t.press(user_id=ME, row_id=rid, action="start", now=T0 + timedelta(hours=1)) == "That session was already used."
