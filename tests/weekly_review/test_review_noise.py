"""Inspection, 2026-12-07: the weekly review listed "claude (Tue 1 Dec)" twenty times and said "Spot checks: none this week." although they
are dormant by his choice."""

from __future__ import annotations

from weekly_review.service import _grouped


def test_repeated_commands_are_counted_once() -> None:
    assert _grouped(("claude (Tue 1 Dec)", "claude (Tue 1 Dec)", "tamper-review (Mon 30 Nov)", "claude (Wed 2 Dec)")) == [
        "claude x3 (Tue 1 Dec, Wed 2 Dec)", "tamper-review (Mon 30 Nov)"]


def test_no_spot_check_line_when_there_were_none() -> None:
    from pathlib import Path
    text = (Path(__file__).parent.parent.parent / "weekly_review" / "service.py").read_text(encoding="utf-8")
    assert '"Spot checks: none this week."' not in text


def test_downtime_counts_only_outside_quiet_hours() -> None:
    from weekly_review.service import Ports, WeeklyReview
    ports = Ports(local=lambda t: t, paused=lambda t: False, commitments=lambda a, b: [], evaluations=lambda a, b: [],
                  quiet=lambda at: at.hour >= 22 or at.hour < 7)
    review = WeeklyReview(None, user_id="u", ports=ports)
    row = lambda a, b, minutes, moved=0: {"down_since": a, "back_at": b, "minutes": minutes, "deadlines_moved": moved}   # noqa: E731
    assert review._awake(row("2026-12-01T21:00:00Z", "2026-12-02T07:00:00Z", 600)) == (60, 0)
    assert review._awake(row("2026-12-01T23:00:00Z", "2026-12-02T05:00:00Z", 360)) is None          # the PC slept overnight: not news
    assert review._awake(row("2026-12-01T23:00:00Z", "2026-12-02T05:00:00Z", 360, moved=1)) == (0, 1)
    awake, _ = review._awake(row("2026-12-07T05:53:00Z", "2026-12-07T14:02:00Z", 489))               # school today: 07:00 to 14:02
    assert abs(awake - 422) <= 5                                                                       # 5-minute steps
