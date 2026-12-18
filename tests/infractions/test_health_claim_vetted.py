"""D235 (owner, 2026-12-18: "Yes, change the health review rule"): a health exemption whose extra time the judge already approved on a stated
reason (or Claude extended), and that ended within that time, is not reviewed again for its length; a review names which one and when, and so
does the notice when it goes unanswered. Made-up reasons; no network."""

from __future__ import annotations

from datetime import timedelta
from zoneinfo import ZoneInfo

from infractions.health_claims import claim_review_signal, review_reasons
from infrastructure.database import apply_transition
from infrastructure.time_format import iso, parse_iso
from tests.exemptions.test_exemptions import WEARER
from tests.exemptions.test_judged_exemptions import APPROVE, DECLINE
from tests.exemptions.test_more_time import running
from tests.infractions.test_detectors import NOW
from tests.infractions.test_health_claims import Claims

PRAGUE = ZoneInfo("Europe/Prague")


def _row(*, vetted: bool, hours_approved: float):
    return {"id": "x1", "user_id": "u", "kind": "exemption", "opened_at": iso(NOW), "reason": "It hurts.",
            "expires_at": iso(NOW + timedelta(hours=hours_approved)), "extension_vetted_at": iso(NOW) if vetted else None}


def _claim(w, row, ended):
    return apply_transition(w.core, write=lambda tx, _s: w.raise_claim(tx, {**row, "user_id": w.user if hasattr(w, "user") else row["user_id"]},
                                                                       ended, [], ended))


def test_length_alone_is_no_reason_once_vetted() -> None:
    assert review_reasons(started_at=NOW, ended_at=NOW + timedelta(hours=50), declined=[], now=NOW + timedelta(hours=50), vetted=True) == []
    assert review_reasons(started_at=NOW, ended_at=NOW + timedelta(hours=50), declined=["x"], now=NOW, vetted=True)   # a declined request still counts


def test_a_vetted_exemption_ended_in_time_is_not_reviewed(tmp_path) -> None:
    w = Claims(tmp_path)
    row = {**_row(vetted=True, hours_approved=72), "user_id": _user()}
    assert apply_transition(w.core, write=lambda tx, _s: w.raise_claim(tx, row, NOW + timedelta(hours=56), [], NOW + timedelta(hours=56))) is False
    assert w.status() == []


def test_past_its_approved_end_or_never_vetted_it_is_still_reviewed(tmp_path) -> None:
    w = Claims(tmp_path)
    late = {**_row(vetted=True, hours_approved=48), "user_id": _user()}
    assert apply_transition(w.core, write=lambda tx, _s: w.raise_claim(tx, late, NOW + timedelta(hours=56), [], NOW + timedelta(hours=56))) is True
    w2 = Claims(tmp_path / "b")
    plain = {**_row(vetted=False, hours_approved=72), "user_id": _user()}
    assert apply_transition(w2.core, write=lambda tx, _s: w2.raise_claim(tx, plain, NOW + timedelta(hours=56), [], NOW + timedelta(hours=56))) is True


def test_the_question_and_the_silence_notice_say_which_one(tmp_path) -> None:
    w = Claims(tmp_path)
    w.raise_claim = claim_review_signal(w.signals, trust_domain="honesty", local_zone=PRAGUE)
    start, end = NOW, NOW + timedelta(hours=5)
    row = {**_row(vetted=False, hours_approved=72), "user_id": _user()}
    apply_transition(w.core, write=lambda tx, _s: w.raise_claim(tx, row, end, [], end))
    when = f"from {start.astimezone(PRAGUE).day} {start.astimezone(PRAGUE).strftime('%b %H:%M')} to {end.astimezone(PRAGUE).day} {end.astimezone(PRAGUE).strftime('%b %H:%M')}"
    assert when in w.wearer_cards()[0]["text"]
    w.advance(end + timedelta(days=2))
    silence = [c["text"] for c in w.wearer_cards() if "didn't explain this in time" in c["text"]]
    assert silence and when in silence[0] and "health exemption" in silence[0]


def test_a_judged_extension_marks_it_vetted_and_a_declined_one_does_not(tmp_path) -> None:
    w = running(tmp_path, APPROVE)
    assert w.exemption()["extension_vetted_at"] is None
    w.service.ask_longer(WEARER, "Can I extend my exemption by a day? The trip runs over and we stay at the lake.", w.at)
    assert w.exemption()["extension_vetted_at"] is not None
    d = running(tmp_path / "d", DECLINE)
    d.service.ask_longer(WEARER, "Can I extend it by a day? I just like it off.", d.at)
    assert d.exemption()["extension_vetted_at"] is None


def test_claude_extending_marks_it_vetted(tmp_path) -> None:
    w = running(tmp_path)
    row = w.exemption()
    end = parse_iso(row["expires_at"])
    assert w.service.extend_by_claude(row["id"], end + timedelta(hours=12), reason="Still healing; rest it.", now=w.at) is not None
    assert w.exemption()["extension_vetted_at"] is not None


def _user():
    from tests.infractions.test_detectors import USER
    return USER
