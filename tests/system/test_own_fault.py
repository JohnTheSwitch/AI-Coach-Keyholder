"""D285 (owner, 2026-12-23): the bot finds its own mistakes: misses it caused, replies that deny the records. No network, no model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from audit_log.service import record_downtime
from infrastructure.time_format import iso
from lines.service import LineService, get_lines_owed
from notifications.queue import NotificationQueue
from system.fact_check import FactCheck, denies_giving, denies_open_task
from system.own_fault import OwnFault, busy_spans, wire_own_fault
from tests.lines.test_lines import U, core, rows

DAY = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)
CANCELLED = {"kind": "obedience task", "task": "Kneel for 5 minutes. Photo: from the chin down.", "state": "cancelled, no consequence"}
OPEN = {"kind": "obedience task", "task": "Wear the collar for an hour.", "state": "in Chaster, photo not sent yet"}


def say(db, role, text, at, model=None):
    with db.transaction() as tx:
        tx.execute("INSERT INTO conversation_messages (id, created_at, role, content, from_model) VALUES (?, ?, ?, ?, ?)",
                   (f"{role}{at.isoformat()}", iso(at), role, text, model))


def fault(db, *, off=True, photos=True):
    return OwnFault(db, user_id=U, local=lambda t: t, off_counts=off, photos=lambda: photos)


@pytest.mark.parametrize("text, start, end", [
    ("Walking the dog now. This afternoon my family is going out to a fair at the market.", 12, 18),
    ("A group of us are going out caroling tonight.", 17, 24),
    ("I'm at a party right now, sorry", 9, 12),
    ("We're going to a concert at 7pm.", 18.5, 22),
    ("I have a cinema today", 9, 24),
    ("I am at my parents for dinner at the moment, later I get my presents", 9, 15),
    ("I'm at my family's right now", 9, 12),
])
def test_what_being_out_sounds_like(text, start, end) -> None:
    [(lo, hi)] = busy_spans(text, DAY)
    midnight = DAY.replace(hour=0)
    assert (lo - midnight, hi - midnight) == (timedelta(hours=start), timedelta(hours=end))


@pytest.mark.parametrize("text", ["I work from home today.", "I'm still taking him out just in case", "I may go out this afternoon", "I'm out of coffee", "We went to a concert",
                                  "Are you busy tonight?", "Tomorrow I'm going to a party", "I'm not busy today", "I'm at the gym now", "Dogs needed to be let out"])
def test_what_is_no_reason(text) -> None:
    assert busy_spans(text, DAY) == []


def test_a_check_in_sent_while_they_were_out_as_they_had_said(tmp_path) -> None:
    db = core(tmp_path)
    say(db, "user", "This afternoon we're going out to a market.", DAY)
    f = fault(db)
    assert f.check_in(DAY.replace(hour=14), DAY.replace(hour=15)) == "they_had_said_they_were_busy"
    assert f.check_in(DAY.replace(hour=14), DAY.replace(hour=15), any_answer=True) is None
    assert f.check_in(DAY.replace(hour=20), DAY.replace(hour=21)) is None
    assert f.check_in(DAY.replace(hour=8), DAY.replace(hour=8, minute=50)) is None            # said only afterwards


def test_the_bot_being_off_is_a_reason_only_where_it_is_not_their_own_switch(tmp_path) -> None:
    db = core(tmp_path)
    record_downtime(db, down_since=DAY, back_at=DAY + timedelta(minutes=40), deadlines_moved=0, now=DAY + timedelta(minutes=40))
    window = (DAY, DAY + timedelta(hours=1))
    assert fault(db).check_in(*window) == "the_bot_was_off" and fault(db, off=False).check_in(*window) is None
    assert fault(db).check_in(DAY, DAY + timedelta(hours=3)) is None


def task(**more):
    return {"planned_at": iso(DAY), "asked_at": None, "deadline": None, "local_date": "2026-11-18", "catalog_key": "ask"} | more


def test_a_task_it_denied_or_whose_answer_it_lost(tmp_path) -> None:
    db = core(tmp_path)
    f = fault(db)
    late = DAY + timedelta(days=1)
    assert f.task(task(), "unanswered", late) is None
    say(db, "assistant", "I can't generate a response right now. Please try again shortly.", DAY + timedelta(hours=1))
    assert f.task(task(), "unanswered", late) == "its_replies_failed"
    assert f.task(task(deadline=iso(DAY + timedelta(hours=8))), "missed", late) is None        # one failed reply is no reason in a whole day
    say(db, "assistant", "You don't have a task for today. Get some sleep.", DAY + timedelta(hours=2), 1)
    assert f.task(task(deadline=iso(DAY + timedelta(hours=8))), "missed", late) == "it_said_there_was_no_task"
    assert f.task(task(), "rejected", late) is None


def test_done_in_words_counts_only_without_photos(tmp_path) -> None:
    db = core(tmp_path)
    say(db, "user", "I've finished my task", DAY + timedelta(hours=1))
    row = task(deadline=iso(DAY + timedelta(hours=8)))
    late = DAY + timedelta(days=1)
    assert fault(db, photos=False).task(row, "missed", late) == "they_had_said_it_was_done" and fault(db).task(row, "missed", late) is None


def test_a_failed_read_changes_nothing(tmp_path) -> None:
    broken = OwnFault(core(tmp_path), user_id=U, local=lambda t: 1 / 0, off_counts=True)
    assert broken.check_in(DAY, DAY + timedelta(hours=1)) is None


def test_a_missed_check_in_and_task_come_off(tmp_path) -> None:
    from tests.obedience.test_obedience import World
    from tests.supervision.test_checkins import MON, Env, local
    env = Env(tmp_path)
    env.svc.own_fault = lambda start, end, any_answer=False: "x"
    env.svc.tick(local(MON, 9))
    due = env.first_due()
    env.svc.tick(due)
    env.svc.tick(due + timedelta(hours=3))
    assert "missed" not in env.statuses() and "skipped" in env.statuses() and env.events("check_in.missed") == []
    (tmp_path / "o").mkdir()
    w = World(tmp_path / "o")
    w.tasks.own_fault = lambda row, outcome, now: "x"
    w.tasks.tick(DAY)
    w.start()
    w.tasks.tick(datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00")) + timedelta(minutes=5))
    assert (w.row()["status"], w.row()["outcome"], w.failures) == ("cancelled", "own_fault", [])


def test_a_late_relock_the_bot_had_allowed(tmp_path) -> None:
    db = core(tmp_path)
    q = NotificationQueue(core=db)
    q.enqueue(user_id=U, kind="settings", dedupe_key="n", text="Relock when you have privacy tonight. If that's late, it won't count against you.", now=DAY)
    f = fault(db)
    assert f.late_relock(DAY + timedelta(minutes=20), DAY + timedelta(hours=2)) is None       # never delivered
    with db.transaction() as tx:
        tx.execute("UPDATE notifications SET status = 'delivered', delivered_at = ?", (iso(DAY),))
    assert f.late_relock(DAY + timedelta(minutes=20), DAY + timedelta(hours=2)) == "told_it_would_not_count"
    assert f.late_relock(DAY + timedelta(hours=5), DAY + timedelta(hours=6)) is None


def test_the_overrun_question_closes_by_itself(tmp_path) -> None:
    from types import SimpleNamespace
    from infractions.excuses import Excuses
    from infractions.signals import InfractionSignals, SignalKind
    db = core(tmp_path)
    signals = InfractionSignals(core=db, excuses=Excuses(db), judge=SimpleNamespace(), register_incident=lambda *a: None, confirm_incident=lambda *a: None)
    signals.raise_signal(user_id=U, kind=SignalKind.EXEMPTION_OVERRUN, subject_id="x", trust_domain="d", detail="d", wearer_text="w", now=DAY,
                         window=(DAY - timedelta(hours=1), DAY))
    signals.told_late_is_fine = lambda start, now: None
    signals.advance(DAY, window_of=None)
    assert signals.rows()[0]["status"] == "waiting"
    signals.told_late_is_fine = lambda start, now: "told"
    signals.advance(DAY, window_of=None)
    assert (signals.rows()[0]["status"], signals.rows()[0]["cleared_reason"]) == ("cleared", "own_fault")


# ---------------------------------------------------------------- replies against the records

def facts(db, *, today=(), yesterday=()):
    return FactCheck(db, user_id=U, local=lambda t: t, tasks=lambda user, at: list(today if at.date() == DAY.date() else yesterday), lines=lambda user: get_lines_owed(db, user))


@pytest.mark.parametrize("said", ["No tasks were assigned yesterday. Enjoy your day.", "I don't recall assigning any tasks recently.", "I didn't give you any lines.",
                                  "There were no tasks."])
def test_a_denial_is_answered_from_the_records(tmp_path, said) -> None:
    db = core(tmp_path)
    assert denies_giving(said) and facts(db).check(said, DAY) is None                          # nothing in the records: it may be right
    right = facts(db, yesterday=[CANCELLED]).check(said, DAY)
    assert "Kneel for 5 minutes" in right and "Photo" not in right and "took it back" in right and "Nothing of that is still to do" in right


def test_no_task_now_is_wrong_only_while_one_is_open(tmp_path) -> None:
    db = core(tmp_path)
    said = "You don't have a task right now."
    assert denies_open_task(said) and facts(db, today=[CANCELLED], yesterday=[CANCELLED]).check(said, DAY) is None
    assert "Wear the collar" in facts(db, today=[OPEN]).check(said, DAY)
    assert facts(db, today=[OPEN]).check("Good. Get it done.", DAY) is None
    assert facts(db, yesterday=[CANCELLED]).check("No tasks were given today.", DAY) is None


def test_release_lines_are_part_of_it(tmp_path) -> None:
    db = core(tmp_path)
    LineService(db, user_id=U).assign_release("", DAY)
    assert "lines before a release; they're not written yet" in facts(db).check("I didn't ask you for any lines.", DAY)


def test_a_wrong_denial_that_got_out_is_put_right_once(tmp_path) -> None:
    db = core(tmp_path)
    say(db, "assistant", "No tasks were assigned yesterday.", DAY)
    say(db, "assistant", "I don't recall assigning any tasks.", DAY + timedelta(minutes=4))
    check = facts(db, yesterday=[CANCELLED])
    assert check.correct_sent(DAY + timedelta(hours=1)) == 1 and check.correct_sent(DAY + timedelta(hours=1)) == 0
    assert facts(db, yesterday=[CANCELLED]).correct_sent(DAY + timedelta(hours=2)) == 0        # nor after a restart
    [note] = rows(db, "SELECT text FROM notifications")
    assert note["text"].startswith("I told you something wrong earlier today.") and "Kneel" in note["text"]


def test_code_and_older_days_are_left_alone(tmp_path) -> None:
    db = core(tmp_path)
    say(db, "assistant", "There were no tasks.", DAY, 0)
    say(db, "assistant", "There were no tasks.", DAY - timedelta(hours=12))
    assert facts(db, yesterday=[CANCELLED]).correct_sent(DAY + timedelta(hours=1)) == 0


def test_the_wiring_reaches_every_part(tmp_path) -> None:
    from types import SimpleNamespace
    checks, obedience, signals = SimpleNamespace(), SimpleNamespace(photos=lambda: False), SimpleNamespace()
    f = wire_own_fault(core(tmp_path), user_id=U, local=lambda t: t, off_counts=False, check_ins=checks, obedience=obedience, signals=signals)
    assert checks.own_fault == f.check_in and obedience.own_fault == f.task and signals.told_late_is_fine == f.late_relock and f._photos() is False


@pytest.mark.parametrize("late, why", [(120, "their_answer_was_taken_late"), (5, None)])
def test_a_task_that_came_long_after_their_answer(tmp_path, late, why) -> None:
    """D288 (live, 2026-12-23): the answer got lost and was taken two hours later, with one hour left for the task."""
    from infrastructure.outbox import DomainEvent, write_event
    db = core(tmp_path)
    say(db, "user", "I’m alone and ready", DAY + timedelta(minutes=20))
    row = task(id="row-1", asked_at=iso(DAY), deadline=iso(DAY + timedelta(hours=4)))
    assert fault(db).task(row, "missed", DAY + timedelta(hours=5)) is None
    with db.transaction() as tx:
        write_event(tx, DomainEvent(event_type="obedience.alone_answered", source_module="obedience", occurred_at=DAY + timedelta(minutes=20 + late),
                                    payload={"obedience_task_id": "row-1", "mode": "alone"}))
    assert fault(db).task(row, "missed", DAY + timedelta(hours=5)) == why


@pytest.mark.parametrize("text, wrong", [
    ("I don't give tasks, darling. But I do love watching you.", True), ("I don\u2019t give tasks, but I'll be thinking of you.", True),
    ("I don't give you tasks when you're ill.", False), ("I don't give tasks that hurt.", False), ("I don't give up on you.", False),
])
def test_never_giving_tasks_is_a_denial(text, wrong) -> None:
    assert denies_giving(text) is wrong


def test_another_wearer_who_had_asked_to_skip_the_workout(tmp_path) -> None:
    db = core(tmp_path)
    say(db, "user", "Could I be excused from today's workout?", DAY + timedelta(hours=1))
    late = DAY + timedelta(days=1)
    workout = task(deadline=iso(DAY + timedelta(hours=8)), catalog_key="training:legs_a")
    assert fault(db).task(workout, "missed", late) == "they_had_asked_to_skip_it"
    assert fault(db, off=False).task(workout, "missed", late) is None                          # the owner's own skips still count
    assert fault(db).task(task(deadline=iso(DAY + timedelta(hours=8))), "missed", late) is None
