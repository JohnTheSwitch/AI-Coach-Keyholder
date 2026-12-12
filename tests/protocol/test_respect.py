"""D186 (owner, 2026-12-12): respect toward the keyholder. An insult opens an incident, the conversation waits for an apology, a second within 7 days also gets
lines. Invented messages; no network, no model."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from lines.service import LineService
from protocol.respect import (ACCEPT_NOTE, APOLOGISE_FIRST, FIRST, OUTBURST, REPEATED, REPEATED_NO_LINES, RESPECT_GROUP, RespectRule)
from tests.lines.test_lines import core

U = "wearer"
T0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


def world(tmp_path, lines_on=True):
    db = core(tmp_path)
    return db, RespectRule(db, user_id=U, lines_on=lambda tx: lines_on)


def events(db):
    with db.transaction() as tx:
        return [(r["event_type"], r["payload"]) for r in tx.fetch_all("SELECT event_type, payload_json AS payload FROM domain_events ORDER BY rowid")]


def say(rule, text, at):
    verdict = rule.before_model(U, text, at)
    return None if verdict is None else (verdict.reply or verdict.note)


def test_an_insult_waits_for_an_apology(tmp_path) -> None:
    db, rule = world(tmp_path)
    assert say(rule, "Hi", T0) is None and not rule.owed()
    assert say(rule, "Sweet dreams, bitch", T0) == FIRST and rule.owed()
    assert say(rule, "What's for dinner?", T0 + timedelta(hours=1)) == APOLOGISE_FIRST
    assert say(rule, "Womp womp", T0 + timedelta(hours=2)) == APOLOGISE_FIRST
    assert say(rule, "I'm sorry, Mistress. That was rude.", T0 + timedelta(hours=3)) == ACCEPT_NOTE and not rule.owed()
    assert say(rule, "What's for dinner?", T0 + timedelta(hours=4)) is None
    assert [e for e, _ in events(db)] == ["respect.insulted", "respect.apologised"]


def test_a_second_insult_within_7_days_gets_lines(tmp_path) -> None:
    db, rule = world(tmp_path)
    say(rule, "Shut up", T0)
    say(rule, "Sorry", T0 + timedelta(minutes=30))
    assert say(rule, "You're pathetic", T0 + timedelta(days=6)) == REPEATED
    kinds = events(db)
    assert kinds[-1][0] == "respect.repeated" and RESPECT_GROUP in kinds[-1][1]
    say(rule, "I apologise", T0 + timedelta(days=6, hours=1))
    assert say(rule, "Fuck off", T0 + timedelta(days=14)) == FIRST           # more than 7 days after the last one


def test_one_outburst_is_one_incident(tmp_path) -> None:
    db, rule = world(tmp_path)
    say(rule, "Fuck you", T0)
    assert say(rule, "Bitch.", T0 + OUTBURST - timedelta(seconds=1)) == APOLOGISE_FIRST
    assert [e for e, _ in events(db)] == ["respect.insulted"]
    assert say(rule, "You stupid cow", T0 + OUTBURST + timedelta(minutes=1)) == REPEATED       # still not sorry, later: another one


def test_health_and_a_hard_moment_always_pass(tmp_path) -> None:
    db, rule = world(tmp_path)
    say(rule, "Shut up", T0)
    for text in ("My cage hurts", "I feel really down today", "This is an emergency", "Fuck off, my chest hurts"):
        assert say(rule, text, T0 + timedelta(hours=1)) is None
    assert rule.owed() and [e for e, _ in events(db)] == ["respect.insulted"]


def test_only_his_and_never_in_the_way(tmp_path) -> None:
    db, rule = world(tmp_path, lines_on=False)
    assert rule.before_model("someone else", "Shut up", T0) is None and rule.before_model(U, "  ", T0) is None
    say(rule, "Shut up", T0)
    say(rule, "Sorry", T0 + timedelta(hours=1))
    assert say(rule, "Shut up", T0 + timedelta(days=1)) == REPEATED_NO_LINES
    broken = RespectRule(SimpleNamespace(transaction=None), user_id=U)
    assert broken.before_model(U, "Shut up", T0) is None


def test_the_lines(tmp_path) -> None:
    db, rule = world(tmp_path)
    service = LineService(db, user_id=U)
    say(rule, "Shut up", T0)
    say(rule, "Sorry", T0 + timedelta(hours=1))
    say(rule, "Shut up", T0 + timedelta(days=1))
    [(kind, payload)] = [e for e in events(db) if e[0] == "respect.repeated"]
    import json
    with db.transaction() as tx:
        service.consumers()[kind](tx, SimpleNamespace(event_type=kind, payload=json.loads(payload), occurred_at=T0 + timedelta(days=1)))
        row = tx.fetch_one("SELECT sentence, required FROM line_assignments")
    assert (row["sentence"], row["required"]) == ("I speak to my Mistress with respect.", 20)
