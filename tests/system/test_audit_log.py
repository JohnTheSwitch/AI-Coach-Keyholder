"""Owner, 2026-11-30 ("Is there something else that would deserve more complex logging?"): owner commands and bot downtime are kept
append-only in the database, fingerprinted by the tamper watch and shown in the weekly review."""

from __future__ import annotations

from datetime import date, timedelta

from audit_log.service import get_downtime, get_operator_actions, record_downtime, record_operator_action
from tests.lines.test_lines import NOW, core as make_core


def test_owner_commands_are_recorded_without_secrets_and_read_only_ones_are_not(tmp_path) -> None:
    core = make_core(tmp_path)
    assert record_operator_action(core, argv=["incident-withdraw", "--owner-id", "o", "--incident-id", "i", "--reason", "r", "--yes"], exit_code=0, now=NOW)
    assert record_operator_action(core, argv=["tenants", "invite", "--api-token", "SECRET"], exit_code=0, now=NOW)
    assert not record_operator_action(core, argv=["economy"], exit_code=0, now=NOW)
    rows = get_operator_actions(core, "2000", "3000")
    assert [r["command"] for r in rows] == ["incident-withdraw", "tenants"] and "SECRET" not in rows[1]["argv_json"]


def test_downtime_is_recorded(tmp_path) -> None:
    core = make_core(tmp_path)
    assert not record_downtime(core, down_since=NOW, back_at=NOW + timedelta(minutes=2), deadlines_moved=0, now=NOW)
    assert record_downtime(core, down_since=NOW, back_at=NOW + timedelta(hours=6, minutes=15), deadlines_moved=2, now=NOW)
    assert get_downtime(core, "2000", "3000")[0]["minutes"] == 375


def test_the_weekly_review_shows_them() -> None:
    from weekly_review.service import WeekFacts, render_week
    text = render_week(WeekFacts(start=date(2026, 11, 23), end=date(2026, 11, 29), operator_actions=("incident-withdraw (Sun 29 Nov)",),
                                 downtime=((375, 2), (60, 0))))
    assert "Owner commands used: incident-withdraw (Sun 29 Nov)" in text and "off 2 times, 7 h 15 min in all (longest 6 h 15 min); 2 deadlines" in text


def test_a_removed_audit_row_is_noticed(tmp_path) -> None:
    from tamper_watch.service import TamperWatch
    core = make_core(tmp_path)
    record_operator_action(core, argv=["incident-withdraw", "--reason", "r"], exit_code=0, now=NOW)
    watch = TamperWatch(core, repo=tmp_path, git=lambda *a: None, raise_finding=lambda f, n: None)
    watch.snapshot(NOW)
    with core.raw_connection() as conn:
        conn.execute("DELETE FROM operator_actions")
        conn.commit()
    found = watch._findings(NOW + timedelta(hours=1))
    assert found and "owner command log" in found[0].facts


def test_claude_reads_are_not_actions_but_its_commands_are(tmp_path) -> None:
    """Owner, 2026-12-01: `claude status|commands|help` and a tamper-review listing are reads; `claude run` and a decided review are recorded."""
    core = make_core(tmp_path)
    assert not record_operator_action(core, argv=["claude", "--owner-id", "o", "status"], exit_code=0, now=NOW)
    assert not record_operator_action(core, argv=["claude", "--owner-id", "o", "commands", "--limit", "2"], exit_code=0, now=NOW)
    assert not record_operator_action(core, argv=["tamper-review", "--owner-id", "o"], exit_code=0, now=NOW)
    assert record_operator_action(core, argv=["claude", "--owner-id", "o", "run", "note", "--arg", "text=status", "--reason", "r", "--yes"],
                                  exit_code=0, now=NOW)
    assert record_operator_action(core, argv=["tamper-review", "--owner-id", "o", "--signal-id", "s", "--confirm", "--reason", "r", "--yes"],
                                  exit_code=0, now=NOW)
