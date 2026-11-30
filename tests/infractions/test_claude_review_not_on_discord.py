"""Owner, 2026-11-30 ("Get rid of tamper-review --confirm for the user ... make it not available through discord"): a Claude review is decided
only through the owner CLI that the maintaining AI runs (docs/claude_review.md), never through anything the wearer reaches in Discord: no
command, button, coach action or model path may call it, and the finding's own buttons refuse."""

from __future__ import annotations

from pathlib import Path

from infractions.signals import SignalKind
from tests.infractions.test_detectors import DOMAIN, USER, World
from tests.lines.test_lines import NOW

ROOT = Path(__file__).resolve().parents[2]
DISCORD_FACING = ("bot", "application", "conversation_engine", "coach", "obedience", "exemptions", "lines", "task_board", "custom_tasks")
REVIEW_CALLS = ("review_by_claude", "run_tamper_review", "tamper-review")


def test_nothing_the_wearer_reaches_in_discord_can_decide_a_claude_review() -> None:
    offenders = [str(p.relative_to(ROOT)) for package in DISCORD_FACING for p in (ROOT / package).rglob("*.py")
                 if any(call in p.read_text(encoding="utf-8") for call in REVIEW_CALLS)]
    assert offenders == []


def test_the_findings_own_buttons_refuse(tmp_path) -> None:
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="dirty:x", trust_domain=DOMAIN, now=NOW,
                           detail="The bot started with uncommitted changes to its code.", wearer_text="", facts="f")
    sid = w.q("SELECT id FROM infraction_signals")[0]["id"]
    for action in ("explain", "health", "appeal", "own"):
        assert "Claude's to review" in w.signals.press(user_id=USER, signal_id=sid, action=action, now=NOW).text
    assert w.q("SELECT status FROM infraction_signals")[0]["status"] == "waiting"
