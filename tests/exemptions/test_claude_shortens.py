"""D225 (owner, 2026-12-17: "take the exemption right too"): Claude shortens a running non-health exemption on his records; never a health one."""

from __future__ import annotations

from datetime import timedelta

from infrastructure.time_format import parse_iso
from tests.exemptions.test_more_time import running


def test_claude_shortens_a_social_exemption_and_tells_him(tmp_path) -> None:
    w = running(tmp_path)
    row = w.exemption()
    end = parse_iso(row["expires_at"])
    until = w.at + timedelta(hours=1)
    assert until < end
    assert w.service.shorten_by_claude(row["id"], until, reason="The party ended at nine; you were home by ten.", now=w.at) is not None
    assert parse_iso(w.exemption()["expires_at"]) == until
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT text FROM notifications WHERE dedupe_key LIKE 'exemption:shortened:%'")
        event = tx.fetch_one("SELECT 1 FROM domain_events WHERE event_type = 'exemptions.exemption_shortened'")
    assert note["text"].startswith("Claude shortened your exemption") and "home by ten" in note["text"] and event is not None


def test_never_under_thirty_minutes_never_longer_never_health(tmp_path) -> None:
    w = running(tmp_path)
    row = w.exemption()
    end = parse_iso(row["expires_at"])
    assert w.service.shorten_by_claude(row["id"], w.at + timedelta(minutes=20), reason="r", now=w.at) is None      # time to get home and relock
    assert w.service.shorten_by_claude(row["id"], end + timedelta(hours=1), reason="r", now=w.at) is None           # never longer
    assert w.service.shorten_by_claude("nope", w.at + timedelta(hours=1), reason="r", now=w.at) is None
    with w.core.raw_connection() as conn:
        conn.execute("UPDATE wear_exemptions SET category = 'health' WHERE id = ?", (row["id"],))
        conn.commit()
    assert w.service.shorten_by_claude(row["id"], w.at + timedelta(hours=1), reason="r", now=w.at) is None          # health: never
    assert w.exemption()["expires_at"] == row["expires_at"]


def test_the_command_is_wired_and_refuses_a_time_without_offset(tmp_path) -> None:
    import pytest

    from claude_ops.service import COMMANDS, CommandRefused
    from system.claude_ops_wiring import build_claude_ops
    w = running(tmp_path)
    assert "exemption-shorten" in COMMANDS
    handler = build_claude_ops(w.core, owner_user_id="owner", exemptions=w.service)._handlers["exemption-shorten"]
    with pytest.raises(CommandRefused):
        handler({"exemption_id": w.exemption()["id"], "until": "2026-01-01T10:00"}, "r", w.at)
    until = (w.at + timedelta(hours=2)).isoformat()
    assert "now ends" in handler({"exemption_id": w.exemption()["id"], "until": until}, "seen at the gym", w.at)


def test_claude_gives_more_time_within_three_days_health_too(tmp_path) -> None:
    """D226: Claude may also make an exemption longer, health ones included; never past 3 days at once, never shorter."""
    w = running(tmp_path)
    row = w.exemption()
    end = parse_iso(row["expires_at"])
    assert w.service.extend_by_claude(row["id"], end - timedelta(hours=1), reason="r", now=w.at) is None            # never shorter
    assert w.service.extend_by_claude(row["id"], end + timedelta(days=3, hours=1), reason="r", now=w.at) is None    # at most 3 days
    with w.core.raw_connection() as conn:
        conn.execute("UPDATE wear_exemptions SET category = 'health' WHERE id = ?", (row["id"],))
        conn.commit()
    assert w.service.extend_by_claude(row["id"], end + timedelta(hours=12), reason="Still healing; rest it.", now=w.at) is not None
    assert parse_iso(w.exemption()["expires_at"]) == end + timedelta(hours=12)
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT text FROM notifications WHERE dedupe_key LIKE 'exemption:claude_extended:%'")
    assert note["text"].startswith("Claude gave your exemption more time") and "Still healing" in note["text"]
