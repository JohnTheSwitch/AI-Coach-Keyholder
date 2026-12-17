"""D229 (owner, 2026-12-17: "pardon me but decide to run the photo check-in now again"): Claude orders a photo check-in now."""

from __future__ import annotations

from datetime import timedelta

from supervision.checkins import CLAUDE_PHOTO_SLOT
from tests.supervision.test_checkins import MON, local
from tests.supervision.test_photo_check_ins import photo_env, photos


def test_an_ordered_photo_check_in_goes_out_and_a_picture_answers_it(tmp_path) -> None:
    e = photo_env(tmp_path, score=0.9, fraction=0.99)
    assert e.svc.order_photo_by_claude(local(MON, 14), reason="r") is None       # work hours: it would only be skipped
    at = local(MON, 18)
    row_id = e.svc.order_photo_by_claude(at, reason="excused a missed one; checking again")
    assert row_id and e.svc.order_photo_by_claude(at + timedelta(minutes=1), reason="r") is None        # one a day
    e.svc.tick(at)
    [row] = [r for r in photos(e) if r["slot_index"] == CLAUDE_PHOTO_SLOT]
    assert row["status"] == "sent"
    e.pictures.append(at + timedelta(minutes=10))
    e.svc.tick(at + timedelta(minutes=11))
    assert [r for r in photos(e) if r["slot_index"] == CLAUDE_PHOTO_SLOT][0]["status"] == "answered"


def test_never_without_photo_consent(tmp_path) -> None:
    e = photo_env(tmp_path, consent=False, score=0.9)
    assert e.svc.order_photo_by_claude(local(MON, 18), reason="r") is None


def test_the_command_is_wired() -> None:
    from types import SimpleNamespace

    from claude_ops.service import COMMANDS
    from system.claude_ops_wiring import build_claude_ops
    assert "photo-check" in COMMANDS
    ops = build_claude_ops(None, owner_user_id="o", check_ins=SimpleNamespace(order_photo_by_claude=lambda now, reason: "c1"))
    assert ops._handlers["photo-check"]({}, "r", None) == "photo check-in c1 ordered"
