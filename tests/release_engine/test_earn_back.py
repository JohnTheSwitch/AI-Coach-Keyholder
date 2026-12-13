"""D197 (owner, 2026-12-13): the second token of a slip during a Penalty Window comes back after seven clean, earning days with no other slip
charged in between; once; a withdrawal takes it back with the rest. Invented dates, no network."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from release_engine.caged import EARN_BACK_REASON, charge_in_transaction, earn_back_in_transaction, refund_in_transaction
from release_engine.ledger import balance
from tests.lines.test_lines import core as make_core

U = "u"
SLIP = datetime(2026, 3, 2, 6, 0, tzinfo=timezone.utc)
local_day = lambda at: at.date()
day_end = lambda d: datetime.combine(d + timedelta(days=1), time(0, 0), tzinfo=timezone.utc)


def _day(core, d: date, *, clean=1, paused=0, progress="0.3") -> None:
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, violations, trust_used, "
                     "progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at, paused) VALUES (?, ?, 0, 0, 0, 0, 0, '0.5', ?, '0', 0, ?, 0, '0', ?, ?)",
                     (U, d.isoformat(), progress, clean, d.isoformat() + "T23:00:00Z", paused))
        conn.commit()


def _back(core, now):
    with core.transaction() as tx:
        return earn_back_in_transaction(tx, user_id=U, now=now, local_day=local_day, day_end=day_end)


def _setup(tmp_path, *, cost=2):
    core = make_core(tmp_path)
    with core.transaction() as tx:
        charge_in_transaction(tx, user_id=U, incident_id="i1", now=SLIP, cost=cost)
    return core


def test_seven_clean_days_give_one_token_back_once(tmp_path) -> None:
    core = _setup(tmp_path)
    days = [date(2026, 3, d) for d in (3, 4, 6, 7, 8, 9)]
    for d in days:
        _day(core, d)
    _day(core, date(2026, 3, 5), clean=0, paused=1, progress="0")          # a paused day neither counts nor breaks it
    _day(core, date(2026, 3, 10), progress="0")                             # clean, but an incident: earned nothing, does not count
    assert _back(core, datetime(2026, 3, 11, tzinfo=timezone.utc)) == []
    _day(core, date(2026, 3, 11))
    assert _back(core, datetime(2026, 3, 12, tzinfo=timezone.utc)) == [date(2026, 3, 2)]
    assert _back(core, datetime(2026, 3, 13, tzinfo=timezone.utc)) == []
    with core.transaction() as tx:
        assert balance(tx, U) == -1
        assert tx.fetch_one("SELECT reason_code FROM token_ledger WHERE delta = 1")["reason_code"] == EARN_BACK_REASON
        refund_in_transaction(tx, incident_id="i1", now=datetime(2026, 3, 14, tzinfo=timezone.utc))
        assert balance(tx, U) == 0                                          # withdrawn: the charge and the token it gave back both go


def test_another_slip_before_the_seventh_day_keeps_it_at_two(tmp_path) -> None:
    core = _setup(tmp_path)
    for d in range(3, 10):
        _day(core, date(2026, 3, d))
    with core.transaction() as tx:
        charge_in_transaction(tx, user_id=U, incident_id="i2", now=datetime(2026, 3, 6, 12, tzinfo=timezone.utc), cost=1)
    assert _back(core, datetime(2026, 3, 10, tzinfo=timezone.utc)) == []


def test_a_slip_after_the_seventh_day_does_not_take_it_away(tmp_path) -> None:
    core = _setup(tmp_path)
    for d in range(3, 10):
        _day(core, date(2026, 3, d))
    with core.transaction() as tx:
        charge_in_transaction(tx, user_id=U, incident_id="i2", now=datetime(2026, 3, 10, 12, tzinfo=timezone.utc), cost=1)
    assert _back(core, datetime(2026, 3, 11, tzinfo=timezone.utc)) == [date(2026, 3, 2)]


def test_a_one_token_slip_has_nothing_to_give_back(tmp_path) -> None:
    core = _setup(tmp_path, cost=1)
    for d in range(3, 10):
        _day(core, date(2026, 3, d))
    assert _back(core, datetime(2026, 3, 10, tzinfo=timezone.utc)) == []
