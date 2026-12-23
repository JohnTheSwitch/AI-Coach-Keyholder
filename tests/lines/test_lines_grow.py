"""D221 (Claude, 2026-12-17, under the owner's mandate to tighten): owed lines that sit unwritten grow by GROW_LINES on an evaluated day with
none written, at most GROW_CAP per assignment. Never on a paused day or a day a health need ran; never for another wearer (off by default)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from lines.service import GROW_CAP, GROW_LINES, LineService
from tests.lines.test_lines import U, assign, core, rows

ASSIGNED = datetime(2026, 11, 14, 20, 0, tzinfo=timezone.utc)          # tests.lines.test_lines.NOW: when `assign` assigns
EVALUATED = datetime(2026, 11, 19, 5, 50, tzinfo=timezone.utc)


def day_done(service, db, day="2026-11-18", *, paused=False, at=EVALUATED):
    payload = {"local_date": day, "clean": False}
    if paused:
        payload["paused"] = True
    with db.transaction() as tx:
        service.consumers()["daily_evaluation.completed"](tx, SimpleNamespace(payload=payload, occurred_at=at))


def owed(db):
    return rows(db, "SELECT required, done, grown FROM line_assignments ORDER BY created_at, rowid")


def growing(tmp_path, **kw):
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    s.grow_on = True
    assign(s, db, "extension.decision_recorded", **kw)
    return db, s


def test_a_day_with_no_lines_written_grows_the_owed_lines(tmp_path) -> None:
    db, s = growing(tmp_path)
    day_done(s, db)
    assert owed(db) == [{"required": 40 + GROW_LINES, "done": 0, "grown": GROW_LINES}]
    note = rows(db, "SELECT text FROM notifications WHERE dedupe_key = 'lines:grown:2026-11-18'")[0]["text"]
    assert "No lines written on Wednesday" in note and f"grew by {GROW_LINES}" in note and "50 lines owed now" in note
    assert len(rows(db, "SELECT 1 FROM domain_events WHERE event_type = 'lines.grown'")) == 1
    day_done(s, db)                                                    # the same day again: charged once
    assert owed(db)[0]["required"] == 40 + GROW_LINES


def test_growth_stops_at_the_cap(tmp_path) -> None:
    db, s = growing(tmp_path)
    for n in range(5):
        day_done(s, db, (datetime(2026, 11, 18) + timedelta(days=n)).date().isoformat(), at=EVALUATED + timedelta(days=n))
    assert owed(db)[0]["grown"] == GROW_CAP and owed(db)[0]["required"] == 40 + GROW_CAP


def test_fresh_lines_get_their_days_first(tmp_path) -> None:
    db, s = growing(tmp_path)
    day_done(s, db, "2026-11-16", at=datetime(2026, 11, 17, 5, 0, tzinfo=timezone.utc))
    assert owed(db)[0]["required"] == 40


def test_lines_written_that_day_stop_it(tmp_path) -> None:
    db, s = growing(tmp_path)
    s.take(U, "My keyholder trusts me with my breaks, and I use them only for hygiene.", datetime(2026, 11, 18, 18, 0, tzinfo=timezone.utc))
    day_done(s, db)
    assert owed(db) == [{"required": 40, "done": 1, "grown": None}]


def test_a_sheet_photo_under_review_counts_as_written(tmp_path) -> None:
    db, s = growing(tmp_path)
    s._set_review(rows(db, "SELECT id FROM line_assignments")[0]["id"], "pending", datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc))
    day_done(s, db)
    assert owed(db)[0]["required"] == 40


def test_never_on_a_health_break(tmp_path) -> None:
    from health_break.service import HealthBreak
    db, s = growing(tmp_path)
    HealthBreak(db, user_id=U).start("knee", reason="r", now=datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc))
    day_done(s, db)
    assert owed(db)[0]["required"] == 40


def test_never_on_a_paused_day(tmp_path) -> None:
    db, s = growing(tmp_path)
    day_done(s, db, paused=True)
    assert owed(db)[0]["required"] == 40


def test_never_on_a_day_a_health_need_ran(tmp_path) -> None:
    """A health exemption approved two days before and still running that day: a health need never costs."""
    db, s = growing(tmp_path)
    with db.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, category, hours, status, created_at, decided_at, expires_at, kind) "
                     "VALUES ('h', ?, 'health', 72, 'approved', '2026-11-16T05:00:00.000000Z', '2026-11-16T05:00:01.000000Z', "
                     "'2026-11-19T05:00:00.000000Z', 'exemption')", (U,))
        conn.commit()
    day_done(s, db)
    assert owed(db)[0]["required"] == 40


def test_a_health_exemption_that_ended_before_the_day_does_not_excuse_it(tmp_path) -> None:
    db, s = growing(tmp_path)
    with db.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, category, hours, status, created_at, decided_at, expires_at, ended_at, kind) "
                     "VALUES ('h', ?, 'health', 24, 'ended', '2026-11-15T05:00:00.000000Z', '2026-11-15T05:00:01.000000Z', "
                     "'2026-11-16T05:00:00.000000Z', '2026-11-16T05:00:00.000000Z', 'exemption')", (U,))
        conn.commit()
    day_done(s, db)
    assert owed(db)[0]["required"] == 40 + GROW_LINES


def test_off_unless_the_wiring_turns_it_on(tmp_path) -> None:
    """Other wearers: only bug fixes, so nobody but the owner gets this."""
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assign(s, db, "extension.decision_recorded")
    day_done(s, db)
    assert owed(db)[0]["required"] == 40


def test_a_sheet_on_chaster_keeps_its_count(tmp_path) -> None:
    """The Chaster task names the count, so a sheet there never grows; another owed assignment does."""
    db, s = growing(tmp_path, incident="a")
    assign(s, db, "penalty_warning.recorded", incident="b", rule="FALSE_REPORT")
    with db.raw_connection() as conn:
        conn.execute("UPDATE line_assignments SET task_id = 't' WHERE incident_id = 'b'")
        conn.commit()
    day_done(s, db)
    assert [(r["incident_id"], r["required"]) for r in rows(db, "SELECT incident_id, required FROM line_assignments ORDER BY incident_id")] == [
        ("a", 40 + GROW_LINES), ("b", 20)]


def test_release_lines_never_grow(tmp_path) -> None:
    db, s = growing(tmp_path, rule="RELEASE")
    day_done(s, db)
    assert owed(db)[0]["required"] == 40


def test_a_day_corrected_to_paused_takes_its_lines_off_once(tmp_path) -> None:
    """D268: a paused day never grows lines, so a day corrected to one gives them back."""
    db, s = growing(tmp_path)
    day_done(s, db)
    for _ in range(2):
        with db.transaction() as tx:
            s.consumers()["daily_evaluation.corrected"](tx, SimpleNamespace(payload={"days": [{"local_date": "2026-11-18"}]}, occurred_at=EVALUATED))
        assert owed(db) == [{"required": 40, "done": 0, "grown": 0}]
    assert rows(db, "SELECT text FROM notifications WHERE dedupe_key = 'lines:grown:2026-11-18'") == []
