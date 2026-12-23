"""D286 (owner, 2026-12-23): the daily self-check repairs what is clear and reports the rest once. No network, no model."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from infractions.excuses import Excuses
from infractions.signals import InfractionSignals, SignalKind
from infrastructure.time_format import iso
from system.self_check import KEEPS_FAILING, ErrorTally, SelfCheck
from tests.lines.test_lines import U, core, rows
from tests.obedience.test_obedience import World

NOW = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)


def fault(check_in=None, task=None):
    return SimpleNamespace(check_in=lambda start, end, any_answer=False: check_in, task=lambda row, outcome, now: task)


def check(db, *, own=None, **more):
    return SelfCheck(db, user_id=U, local=lambda t: t, own_fault=own or fault(), **more)


def check_in(db, key, status, at):
    with db.transaction() as tx:
        tx.execute("INSERT INTO check_ins (id, user_id, local_date, slot_index, level, due_at, status, sent_at, deadline_at, created_at, updated_at) "
                   "VALUES (?, ?, ?, 0, 2, ?, ?, ?, ?, ?, ?)", (key, U, at.date().isoformat(), iso(at), status, iso(at), iso(at + timedelta(hours=1)), iso(at), iso(at)))


def test_once_a_day_from_four(tmp_path) -> None:
    c = check(core(tmp_path))
    assert c.tick(NOW.replace(hour=3)) is None and c.tick(NOW) is not None and c.tick(NOW + timedelta(hours=5)) is None
    assert c.tick(NOW + timedelta(days=1)) is not None


def test_misses_that_were_the_bots_own_come_off_and_nothing_else(tmp_path) -> None:
    db = core(tmp_path)
    check_in(db, "a", "missed", NOW - timedelta(hours=20))
    assert check(db).run(NOW)["check_ins"] == 0
    assert check(db, own=fault(check_in="the_bot_was_off")).run(NOW)["check_ins"] == 1
    assert rows(db, "SELECT status FROM check_ins")[0]["status"] == "skipped"
    assert len(rows(db, "SELECT 1 AS x FROM domain_events WHERE event_type = 'check_in.voided'")) == 1


def test_hanging_check_ins_close(tmp_path) -> None:
    db = core(tmp_path)
    check_in(db, "old", "sent", NOW - timedelta(days=3))
    check_in(db, "today", "sent", NOW - timedelta(hours=1))
    assert check(db).run(NOW)["hanging_check_ins"] == 1
    assert {r["id"]: r["status"] for r in rows(db, "SELECT id, status FROM check_ins")} == {"old": "skipped", "today": "sent"}


def test_a_hanging_task_and_a_question_without_a_miss(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(NOW)
    w.start()
    row = w.row()
    signals = InfractionSignals(core=w.core, excuses=Excuses(w.core), judge=SimpleNamespace(), register_incident=lambda *a: None, confirm_incident=lambda *a: None)
    signals.raise_signal(user_id=row["user_id"], kind=SignalKind.OBEDIENCE_MISSED, subject_id=row["id"], trust_domain="d", detail="d", wearer_text="w", now=NOW)
    later = NOW + timedelta(days=4)
    c = SelfCheck(w.core, user_id=row["user_id"], local=lambda t: t, own_fault=fault(), obedience=w.tasks)
    first = c.run(later)
    assert first["hanging_tasks"] == 1 and first["findings"] == 0 and (w.row()["status"], w.row()["outcome"], w.failures) == ("cancelled", "own_fault", [])
    assert c.run(later)["findings"] == 1 and signals.rows()[0]["status"] == "cleared"


def _spend(db, key, at):
    with db.transaction() as tx:
        tx.execute("INSERT INTO token_ledger (id, user_id, delta, entry_type, reason_code, authorization_decision_id, created_at) VALUES (?, ?, -1, 'spend', "
                   "'single_barrier_release', ?, ?)", (key, U, f"auth-{key}", iso(at)))


def test_a_release_nobody_started_gives_its_token_back_once(tmp_path) -> None:
    db = core(tmp_path)
    with db.transaction() as tx:
        tx.execute("INSERT INTO release_plans (id, user_id, status, requirement_met_at, target_at, seed, created_at, updated_at) VALUES ('p', ?, 'authorized', ?, ?, 1, ?, ?)",
                   (U, *[iso(NOW)] * 4))
        tx.execute("INSERT INTO release_offers (id, user_id, plan_id, offered_at, ends_at, started_at) VALUES ('o', ?, 'p', ?, ?, ?)",
                   (U, iso(NOW - timedelta(hours=30)), iso(NOW), iso(NOW - timedelta(hours=20))))
    _spend(db, "before-offers", NOW - timedelta(hours=40))
    _spend(db, "started", NOW - timedelta(hours=20) + timedelta(minutes=2))
    assert check(db).run(NOW)["releases"] == 0
    _spend(db, "by-itself", NOW - timedelta(hours=8))
    assert check(db).run(NOW)["releases"] == 1 and check(db).run(NOW)["releases"] == 0


def test_only_what_it_cannot_settle_is_told(tmp_path) -> None:
    db = core(tmp_path)
    told = []
    tally = ErrorTally()
    log = logging.getLogger("ai_coach_keyholder.some_part")
    for n in range(KEEPS_FAILING):
        tally.handle(log.makeRecord(log.name, logging.ERROR, "f", 1, "Reading %s failed.", (f"secret{n}",), None))
    tally.handle(log.makeRecord(log.name, logging.ERROR, "f", 1, "Once only.", (), None))
    with db.transaction() as tx:
        tx.execute("INSERT INTO notifications (id, user_id, kind, dedupe_key, text, status, next_attempt_at, created_at) VALUES ('n', ?, 'settings', 'k', 'private words', 'failed', ?, ?)",
                   (U, iso(NOW), iso(NOW - timedelta(hours=3))))
    c = check(db, tell_owner=lambda key, text: told.append((key, text)), errors=tally)
    assert c.run(NOW)["told"] == 2
    said = " ".join(t for _, t in told)
    assert "Reading %s failed." in said and "secret" not in said and "private words" not in said and "Once only" not in said


def test_errors_of_every_part_of_the_bot_count_and_of_libraries_do_not() -> None:
    tally = ErrorTally()
    for name in ("punishments.service", "discord.gateway"):
        for _ in range(KEEPS_FAILING):
            tally.handle(logging.getLogger(name).makeRecord(name, logging.ERROR, "f", 1, f"{name} failed.", (), None))
    assert tally.take() == [("punishments.service failed.", KEEPS_FAILING)] and tally.take() == []


def test_one_broken_part_does_not_stop_the_others(tmp_path) -> None:
    db = core(tmp_path)
    check_in(db, "a", "missed", NOW - timedelta(hours=20))
    check_in(db, "old", "sent", NOW - timedelta(days=3))
    found = check(db, own=SimpleNamespace(check_in=lambda *a, **k: 1 / 0, task=None)).run(NOW)
    assert "check_ins" not in found and found["hanging_check_ins"] == 1
