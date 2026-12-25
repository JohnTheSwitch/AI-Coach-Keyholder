"""D296 (live, 2026-12-24): a wearer says the lines are written while nothing has arrived. Made-up words; no network."""

from __future__ import annotations

from datetime import timedelta

import pytest

from infrastructure.time_format import iso
from lines.service import LineService
from tests.lines.test_lines import NOW, U, assign, core, rows
from tests.recovery_tasks.test_recovery_tasks import FakeChaster


def said(db, role, text, at):
    with db.transaction() as tx:
        tx.execute("INSERT INTO conversation_messages (id, created_at, role, content) VALUES (?, ?, ?, ?)", (f"{role}{at.isoformat()}", iso(at), role, text))


@pytest.mark.parametrize("text", ["I have written then lines sir. And I'm ready for my task", "I wrote the lines", "I\u2019ve finished my 10 lines, Miss", "Hello Sir. The lines are done",
                                  "I did all of my lines"])
def test_it_says_what_is_missing(tmp_path, text) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assert s.written_claim(U, text) is None                                # nothing open
    assign(s, db, "penalty_warning.recorded")
    told = s.written_claim(U, text)
    assert "haven't reached me" in told and "20 x \"" in told
    assert s.written_claim("somebody else", text) is None


@pytest.mark.parametrize("text", ["I haven't written the lines", "Should I have written the lines?", "I will do the lines tonight", "I did my workout", "I have written my reports",
                                  "If I did the lines now", "I drew some lines", "I did not do the lines"])
def test_other_words(tmp_path, text) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assign(s, db, "penalty_warning.recorded")
    assert s.written_claim(U, text) is None


def test_on_paper_the_photo_counts(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    s.paper = FakeChaster()
    assign(s, db, "penalty_warning.recorded")
    assert "photo" in s.written_claim(U, "I wrote the lines") and "haven't reached me" not in s.written_claim(U, "I wrote the lines")


def test_one_that_got_no_answer_gets_it_once(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assign(s, db, "penalty_warning.recorded")
    at = NOW + timedelta(hours=1)
    said(db, "user", "I have written the lines", at)
    said(db, "assistant", "Your task for today is ready.", at)
    assert s.answer_missed_claim(at) == 0                                  # its reply may still be on the way
    later = at + timedelta(minutes=10)
    assert s.answer_missed_claim(later) == 1 and s.answer_missed_claim(later) == 0
    assert "haven't reached me" in rows(db, "SELECT text FROM notifications WHERE dedupe_key LIKE 'lines:claimed:%'")[0]["text"]


def test_an_answered_one_or_lines_that_came_later_are_left_alone(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    at = NOW - timedelta(hours=1)
    said(db, "user", "I have written the lines", at)
    assign(s, db, "penalty_warning.recorded")
    assert s.answer_missed_claim(NOW) == 0                                 # the set is newer than what they said
    said(db, "user", "I wrote the lines", NOW + timedelta(minutes=10))
    said(db, "assistant", "The lines haven't reached me, so they don't count yet.", NOW + timedelta(minutes=10))
    assert s.answer_missed_claim(NOW + timedelta(hours=1)) == 0
