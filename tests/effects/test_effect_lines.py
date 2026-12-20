"""D249 (owner, 2026-12-20, policy 2): each choice and what it led to, in one line; Trust only as a direction, never a number."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from effects.service import SETTLE, EffectsRecord, get_effects_between
from infrastructure.database import Database as CoreDatabase
from tests.migrated import apply_all_migrations

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
ME = "u-owner"


@pytest.fixture
def fx(tmp_path):
    core = CoreDatabase(tmp_path / "e.db")
    apply_all_migrations(core)
    return core, EffectsRecord(core, user_id=ME)


def feed(core, rec, event_type, payload, at=T0, eid=None):
    event = SimpleNamespace(id=eid or f"{event_type}:{at.isoformat()}", event_type=event_type, payload=payload, occurred_at=at)
    with core.transaction() as tx:
        rec.consumers()[event_type](tx, event)


def told(core) -> list[str]:
    with core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind IN ('effects', 'effects_small') ORDER BY created_at, text")]


def test_an_incident_and_everything_it_led_to_come_in_one_line(fx) -> None:
    core, rec = fx
    feed(core, rec, "incident.confirmation_changed", {"incident_id": "i1", "rule_group_id": "CAGED_ORGASM", "new_confirmation": "confirmed"})
    feed(core, rec, "penalty_warning.recorded", {"incident_id": "i1"})
    feed(core, rec, "lines.assigned", {"incident_id": "i1", "required": 20, "line_assignment_id": "l1"})
    feed(core, rec, "trust_domain.recalculated", {"domain_id": "routine", "previous_score": 1.0, "new_score": 0.9, "triggered_by": "incident"}, at=T0 + timedelta(seconds=5))
    rec.tick(T0 + timedelta(minutes=1))
    assert told(core) == []                                                     # still settling
    rec.tick(T0 + SETTLE + timedelta(minutes=1))
    [line] = told(core)
    assert line == "**Orgasm while caged confirmed** \u2192 Warning \u00b7 +20 lines \u00b7 Routine Trust falling"
    assert "0.9" not in line and "1.0" not in line                            # never a Trust number
    rec.tick(T0 + timedelta(minutes=30))
    assert len(told(core)) == 1                                                 # told once


def test_a_day_shows_its_token_and_streak(fx) -> None:
    core, rec = fx
    day = lambda d, **kw: feed(core, rec, "daily_evaluation.completed", {"local_date": f"2026-12-{d}", "paused": False, **kw},
                               at=T0 + timedelta(seconds=int(d)))
    day("19", tokens_earned=1, clean=True, streak=5)
    day("20", tokens_earned=0, clean=False, streak=0)
    day("21", tokens_earned=0, clean=False, streak=0)
    day("22", tokens_earned=0, clean=False, streak=5, paused=True)
    rec.tick(T0 + timedelta(minutes=10))
    assert told(core) == ["**19 Dec: a clean day** \u2192 +1 release token \u00b7 clean streak 5 days",
                          "**20 Dec: not a clean day** \u2192 clean streak back to 0",
                          "**21 Dec: not a clean day** \u2192 clean streak still 0"]


def test_trust_moves_are_told_with_what_moved_them(fx) -> None:
    core, rec = fx
    feed(core, rec, "trust_domain.recalculated", {"domain_id": "hygiene", "previous_score": 0.6, "new_score": 0.65, "triggered_by": "hygiene_opening"})
    feed(core, rec, "trust_domain.recalculated", {"domain_id": "routine", "previous_score": 0.9, "new_score": 0.95, "triggered_by": "check_in"},
         eid="t-checkin")
    feed(core, rec, "trust_domain.recalculated", {"domain_id": "honesty", "previous_score": 0.7, "new_score": 0.6, "triggered_by": "incident"},
         eid="t-lonely")
    rec.tick(T0 + timedelta(minutes=30))
    assert told(core) == ["**Relocked on time** \u2192 Hygiene Trust rising"]       # check-ins left out; an incident's fall needs its incident


def test_one_line_never_repeats_an_effect_and_an_opened_window_is_not_also_longer(fx) -> None:
    core, rec = fx
    feed(core, rec, "incident.confirmation_changed", {"incident_id": "i1", "rule_group_id": "HYGIENE_MISUSE", "new_confirmation": "confirmed"})
    for n, (t, p) in enumerate([("lines.assigned", {"incident_id": "i1", "required": 40}),
                                ("penalty_window.started", {"incident_ids": ["i1"]}), ("penalty_window.extended", {}),
                                ("trust_domain.recalculated", {"domain_id": "hygiene", "previous_score": 0.8, "new_score": 0.7, "triggered_by": "incident"}),
                                ("trust_domain.recalculated", {"domain_id": "hygiene", "previous_score": 0.7, "new_score": 0.68, "triggered_by": "hygiene_misuse"})]):
        feed(core, rec, t, p, eid=f"e{n}")
    rec.tick(T0 + timedelta(minutes=10))
    assert told(core) == ["**Hygiene opening misused confirmed** \u2192 +40 lines \u00b7 Penalty window opened \u00b7 Hygiene Trust falling"]


def test_lines_grown_and_done_are_told_and_the_record_can_be_read(fx) -> None:
    core, rec = fx
    feed(core, rec, "lines.grown", {"line_assignment_id": "l1", "local_date": "2026-12-18", "added": 5})
    feed(core, rec, "lines.completed", {"line_assignment_id": "l1", "verified": True}, at=T0 + timedelta(hours=1))
    rec._owed = lambda: 100
    rec.tick(T0 + timedelta(hours=2))
    assert told(core) == ["**No lines written yesterday** \u2192 +5 lines on your oldest set",
                          "**Set of lines done** \u2192 100 lines still owed"]
    got = get_effects_between(core, ME, T0 - timedelta(hours=1), T0 + timedelta(hours=3))
    assert [g["effect_text"] for g in got] == ["+5 lines on your oldest set"]
    assert got[0]["cause_text"] == "No lines written yesterday"


def test_the_same_event_twice_is_recorded_once(fx) -> None:
    core, rec = fx
    for _ in range(2):
        feed(core, rec, "lines.grown", {"line_assignment_id": "l1", "local_date": "2026-12-18", "added": 5}, eid="same")
    with core.transaction() as tx:
        assert tx.fetch_one("SELECT COUNT(*) AS n FROM effect_lines")["n"] == 2       # its cause and its effect
