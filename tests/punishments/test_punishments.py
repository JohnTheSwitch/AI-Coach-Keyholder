"""D253 (owner, 2026-12-20, idea 1 as a trial): the keyholder chooses lines, kneeling or corner time for a Warning (never the same kind
twice in a row); a penalty window keeps its lines and adds a day without toy sessions, never more than 3 in a row."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import apply_transition
from lines.service import LINES_WARNING, LINES_WINDOW, LineService
from punishments.service import MAX_TOY_FREE_IN_A_ROW, Punishments, get_toy_free
from tests.migrated import apply_all_migrations

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
ME = "u-owner"


@pytest.fixture
def fx(tmp_path):
    core = CoreDatabase(tmp_path / "p.db")
    apply_all_migrations(core)
    state = {"on": True}
    planned = []
    p = Punishments(core, user_id=ME, today=lambda now: date(2026, 12, 20), on_in_transaction=lambda tx: state["on"],
                    plan_task=lambda day, kind, text, now: planned.append((day, kind, text)) or f"task{len(planned)}", rng=random.Random(1))
    lines = LineService(core, user_id=ME)
    lines.punish = p
    return core, p, lines, state, planned


def warn(core, lines, incident, at=T0, required=LINES_WARNING):
    event = SimpleNamespace(id=f"e-{incident}", payload={"incident_id": incident, "rule_group_id": "OBEDIENCE_TASK_MISSED"}, occurred_at=at)
    apply_transition(core, write=lambda tx, _s: lines._assign(tx, event, required))


def lines_rows(core):
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all("SELECT incident_id, required FROM line_assignments ORDER BY created_at")]


def choices(core):
    with core.transaction() as tx:
        return [r["kind"] for r in tx.fetch_all("SELECT kind FROM punishment_choices ORDER BY chosen_at, rowid")]


def test_a_warning_gets_a_chosen_kind_never_the_same_twice_and_lines_only_when_lines(fx) -> None:
    core, p, lines, _s, planned = fx
    for n in range(8):
        warn(core, lines, f"i{n}", at=T0 + timedelta(minutes=n))
    kinds = choices(core)
    assert len(kinds) == 8 and all(a != b for a, b in zip(kinds, kinds[1:])) and set(kinds) <= {"lines", "kneel", "corner"}
    assert len(lines_rows(core)) == kinds.count("lines")
    p.tick(T0 + timedelta(hours=1))
    assert [k for _d, k, _t in planned] == [k for k in kinds if k != "lines"]
    assert all("Photo at the end" in t and "timer" in t for _d, _k, t in planned)
    p.tick(T0 + timedelta(hours=2))
    assert len(planned) == kinds.count("kneel") + kinds.count("corner")                # planned once


def test_switched_off_means_plain_lines(fx) -> None:
    core, _p, lines, state, _planned = fx
    state["on"] = False
    for n in range(3):
        warn(core, lines, f"i{n}", at=T0 + timedelta(minutes=n))
    assert len(lines_rows(core)) == 3 and choices(core) == []


def test_a_window_keeps_its_lines_and_adds_a_toy_free_day_never_four_in_a_row(fx) -> None:
    core, p, lines, _s, _planned = fx
    for n in range(5):
        warn(core, lines, f"w{n}", at=T0 + timedelta(minutes=n), required=LINES_WINDOW)
    assert [r["required"] for r in lines_rows(core)] == [LINES_WINDOW] * 5
    with core.transaction() as tx:
        days = [r["local_date"] for r in tx.fetch_all("SELECT local_date FROM toy_free_days ORDER BY local_date")]
    assert days == ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-25", "2026-12-26"]          # a gap after 3 in a row
    assert MAX_TOY_FREE_IN_A_ROW == 3 and get_toy_free(core, ME, "2026-12-21") and not get_toy_free(core, ME, "2026-12-24")
    assert p.blocked(datetime(2026, 12, 20, 12, tzinfo=timezone.utc)) is False


def test_the_effect_line_names_the_choice(tmp_path) -> None:
    from effects.service import EffectsRecord
    core = CoreDatabase(tmp_path / "e.db")
    apply_all_migrations(core)
    rec = EffectsRecord(core, user_id="me")
    feed = lambda t, payload, eid: apply_transition(core, write=lambda tx, _s: rec.consumers()[t](tx, SimpleNamespace(id=eid, payload=payload, occurred_at=T0)))
    feed("incident.confirmation_changed", {"incident_id": "i1", "rule_group_id": "OBEDIENCE_TASK_MISSED", "new_confirmation": "confirmed"}, "a")
    feed("penalty_warning.recorded", {"incident_id": "i1"}, "b")
    feed("punishments.chosen", {"incident_id": "i1", "kind": "kneel", "minutes": 10}, "c")
    rec.tick(T0 + timedelta(minutes=10))
    with core.transaction() as tx:
        [line] = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications")]
    assert line == "**Task missed confirmed** \u2192 Warning \u00b7 10 min kneeling"
