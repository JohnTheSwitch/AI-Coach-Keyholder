"""D254 (owner, 2026-12-20, idea 12 in his own design): every second week (an add week) a week that isn't clean adds a step; in the other
weeks a clean week removes one. Clean = option B plus the training rule; steps are applied by their modules."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from infractions.hygiene import policy_for
from infrastructure.database import Database as CoreDatabase
from ratchet.service import MAX_LEVEL, STEPS, Ratchet, get_ratchet_level, get_ratchet_status, week_is_clean
from tests.migrated import apply_all_migrations

Z = ZoneInfo("Europe/Prague")
FIRST = date(2026, 12, 21)
ME = "u-owner"


def monday_after(week: date, hour: int = 4) -> datetime:
    d = week + timedelta(days=7)
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=Z)


class World:
    def __init__(self, tmp_path) -> None:
        self.core = CoreDatabase(tmp_path / "r.db")
        apply_all_migrations(self.core)
        self.incidents: dict[date, list[str]] = {}
        self.outcomes: dict[str, dict] = {}
        self.makeups: dict[str, str] = {}
        self.paused = 0
        self.r = Ratchet(self.core, user_id=ME, zone=Z, first_week=FIRST,
                         incidents=lambda a, b: [x for d, xs in self.incidents.items() if a.date() <= d < b.date() for x in xs],
                         outcomes=lambda lo, hi: {d: o for d, o in self.outcomes.items() if lo <= d <= hi},
                         makeups=lambda lo, hi: {d: m for d, m in self.makeups.items() if lo <= d <= hi},
                         paused_days=lambda lo, hi: self.paused)
        self.r.start(datetime(2026, 12, 20, 12, tzinfo=Z))

    def week(self, n: int) -> date:
        return FIRST + timedelta(days=7 * n)

    def decide(self, n: int) -> int:
        assert self.r.tick(monday_after(self.week(n)))
        return get_ratchet_level(self.core, ME)


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def test_the_clean_week_rule() -> None:
    assert week_is_clean(incidents=[], short_done=False, training_ok=True)[0]
    assert week_is_clean(incidents=["OBEDIENCE_TASK_MISSED"], short_done=False, training_ok=True)[0]
    assert not week_is_clean(incidents=["OBEDIENCE_TASK_MISSED", "DETECTION_UNANSWERED"], short_done=False, training_ok=True)[0]
    assert week_is_clean(incidents=["OBEDIENCE_TASK_MISSED", "DETECTION_UNANSWERED"], short_done=True, training_ok=True)[0]   # "I like 2"
    assert not week_is_clean(incidents=["CAGED_ORGASM"], short_done=True, training_ok=True)[0]
    assert not week_is_clean(incidents=[], short_done=True, training_ok=False)[0]


def test_add_and_rest_weeks_alternate_as_he_designed(w) -> None:
    w.incidents[w.week(0) + timedelta(days=2)] = ["CAGED_ORGASM"]
    assert w.decide(0) == 1                                        # add week, not clean: +1
    assert w.decide(1) == 0                                        # rest week, clean: -1
    w.incidents[w.week(2) + timedelta(days=1)] = ["HYGIENE_MISUSE"]
    assert w.decide(2) == 1                                        # add week, not clean
    w.incidents[w.week(3) + timedelta(days=1)] = ["HYGIENE_MISUSE"]
    assert w.decide(3) == 1                                        # rest week, not clean: nothing
    assert w.decide(4) == 1                                        # add week, clean: nothing
    assert w.r.tick(monday_after(w.week(4))) is False              # decided once


def test_it_never_passes_8_or_0_and_a_week_without_lock_doesnt_count(w) -> None:
    assert w.decide(0) == 0 and w.decide(1) == 0                  # clean add week: nothing; clean rest week at 0: stays 0
    w.paused = 7
    for d in range(7):
        w.incidents.setdefault(w.week(2) + timedelta(days=d), []).append("CAGED_ORGASM")
    assert w.decide(2) == 0
    w.paused = 0
    level = 0
    for n in range(3, 40):
        w.incidents[w.week(n)] = ["CAGED_ORGASM"]
        level = w.decide(n)
    assert level == MAX_LEVEL == len(STEPS) == 8


def test_training_rules(w) -> None:
    sat, sun = (w.week(0) + timedelta(days=5)).isoformat(), (w.week(0) + timedelta(days=6)).isoformat()
    w.outcomes[sat] = {"catalog_key": "training:legs_b", "status": "cancelled", "outcome": "plans"}
    w.outcomes[sun] = {"catalog_key": "training:upper", "status": "passed", "outcome": "verified"}
    assert w.decide(0) == 0                                        # plans, no make-up that week: counts as done
    mon, wed = w.week(1).isoformat(), (w.week(1) + timedelta(days=2)).isoformat()
    w.outcomes[mon] = {"catalog_key": "training:legs_b", "status": "cancelled", "outcome": "plans"}
    w.makeups[mon] = wed
    w.outcomes[wed] = {"catalog_key": "training:legs_b", "status": "failed", "outcome": "missed"}
    w.outcomes[(w.week(1) + timedelta(days=4)).isoformat()] = {"catalog_key": "training:short:upper_short", "status": "skipped", "outcome": "missed"}
    assert w.r.tick(monday_after(w.week(1)))
    with w.core.transaction() as tx:
        row = tx.fetch_one("SELECT * FROM ratchet_weeks WHERE week_start = ?", (w.week(1).isoformat(),))
    assert row["training_ok"] == 0 and row["clean"] == 0             # its make-up that week was missed
    w.outcomes[(w.week(2) + timedelta(days=5)).isoformat()] = {"catalog_key": "training:legs_b", "status": "cancelled", "outcome": "health_or_safety"}
    w.outcomes[(w.week(2) + timedelta(days=6)).isoformat()] = {"catalog_key": "training:upper", "status": "failed", "outcome": "missed"}
    assert w.decide(2) == 1                                        # missed and not made up: add week +1


def test_monday_before_3_still_waits_and_the_status_line(w) -> None:
    assert w.r.tick(datetime(2026, 12, 28, 2, 0, tzinfo=Z)) is False
    assert "add week" in get_ratchet_status(w.core, ME, datetime(2026, 12, 22, 12, tzinfo=Z), Z)
    assert "starts on Monday 21 Dec" in get_ratchet_status(w.core, ME, datetime(2026, 12, 20, 12, tzinfo=Z), Z)
    w.decide(0)
    assert "rest week" in get_ratchet_status(w.core, ME, datetime(2026, 12, 29, 12, tzinfo=Z), Z)


def test_hygiene_steps_never_go_below_the_floors() -> None:
    assert policy_for(0.75) == policy_for(0.75, 6) and policy_for(0.75).session_minutes == 30
    assert policy_for(0.75, 7).session_minutes == 20 and policy_for(0.75, 7).breaks_per_week == policy_for(0.75).breaks_per_week
    assert policy_for(0.75, 8).breaks_per_week == policy_for(0.75).breaks_per_week - 1
    low = policy_for(0.2, 8)
    assert low.session_minutes == 20 and low.breaks_per_week == 3


def test_the_week_effect_line(tmp_path) -> None:
    from effects.service import EffectsRecord
    from infrastructure.database import apply_transition
    core = CoreDatabase(tmp_path / "e.db")
    apply_all_migrations(core)
    rec = EffectsRecord(core, user_id="me")
    at = datetime(2026, 12, 28, 3, tzinfo=timezone.utc)
    payload = {"week_start": "2026-12-21", "span": "21-27 Dec", "kind": "add", "counted": True, "clean": False, "serious": 1, "minor": 0,
               "training_ok": True, "change": 1, "level_after": 1, "step": STEPS[0]}
    apply_transition(core, write=lambda tx, _s: rec.consumers()["ratchet.week_decided"](tx, SimpleNamespace(id="w", payload=payload, occurred_at=at)))
    rec.tick(at + timedelta(minutes=10))
    with core.transaction() as tx:
        [line] = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications")]
    assert line == "**Week 21-27 Dec (add week): not clean** \u2192 ratchet step 1 added: a stricter tone from your keyholder (now 1/8) \u00b7 1 serious incident"


def test_step_3_makes_sets_longer_and_step_4_shortens_the_answer_time(tmp_path) -> None:
    from infrastructure.database import apply_transition
    from lines.service import LINES_WARNING, RATCHET_EXTRA_LINES, LineService
    from supervision.checkins import CheckInService
    core = CoreDatabase(tmp_path / "l.db")
    apply_all_migrations(core)
    lines = LineService(core, user_id=ME)
    for n, level in enumerate((2, 3)):
        lines.ratchet_level = lambda tx, lv=level: lv
        event = SimpleNamespace(id=f"e{n}", payload={"incident_id": f"i{n}", "rule_group_id": "OBEDIENCE_TASK_MISSED"}, occurred_at=datetime(2026, 12, 22, 10, tzinfo=timezone.utc))
        apply_transition(core, write=lambda tx, _s, e=event: lines._assign(tx, e, LINES_WARNING))
    with core.transaction() as tx:
        assert [r["required"] for r in tx.fetch_all("SELECT required FROM line_assignments ORDER BY incident_id")] == [LINES_WARNING, LINES_WARNING + RATCHET_EXTRA_LINES]
    svc = CheckInService.__new__(CheckInService)
    svc._timeouts = (timedelta(minutes=60), timedelta(minutes=10))
    svc.ratchet_level = lambda: 3
    assert svc._response_timeout() == timedelta(minutes=60)
    svc.ratchet_level = lambda: 4
    assert svc._response_timeout() == timedelta(minutes=48)
