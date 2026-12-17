"""D212 (owner, 2026-12-15: "I want to extend the wear exemption"; "Don't do a button, just when I ask, it understands"): more time on a running
exemption, asked for in plain words; the judge rules on the reason, and a health need gets up to a day more from code when the judge can't decide.
Made-up reasons; no network."""

from __future__ import annotations

from datetime import timedelta

import pytest

from exemptions.service import EXTEND_REPLY_WINDOW, extra_hours, is_extension_request
from infrastructure.time_format import parse_iso
from tests.exemptions.test_exemptions import WEARER
from tests.exemptions.test_judged_exemptions import APPROVE, DECLINE, ask, world

SOON = timedelta(minutes=10)


def running(tmp_path, *answers):
    w = world(tmp_path, APPROVE, *answers)
    ask(w)
    w.service.give_reason(WEARER, "Swimming pool with friends this evening, changing room together.", w.at)
    assert w.exemption()["status"] == "approved"
    return w


@pytest.mark.parametrize("text, hours", [("Can I extend my exemption?", None), ("I need another day", 24), ("12 more hours please", 12),
                                         ("Could I have two more days?", 48), ("Can I keep it off longer?", None), ("Can I have half a day more?", 12)])
def test_plain_words_are_understood(text, hours) -> None:
    assert is_extension_request(text) and extra_hours(text) == hours


@pytest.mark.parametrize("text", ["I slept longer today", "The workout took more time than usual", "Thanks for the exemption"])
def test_remarks_are_not_requests(text) -> None:
    assert not is_extension_request(text)


def test_without_a_reason_it_asks_and_the_next_message_is_judged(tmp_path) -> None:
    w = running(tmp_path, APPROVE)
    end = parse_iso(w.exemption()["expires_at"])
    out = w.service.ask_longer(WEARER, "12 more hours please", w.at)
    assert out.text.startswith("12 hours more: what's still going on?") and w.service.awaiting_reason(WEARER)
    out = w.service.give_reason(WEARER, "The trip runs over: we stay the night at the lake.", w.at + SOON)
    row = w.exemption()
    assert "now ends at" in out.text and parse_iso(row["expires_at"]) == end + timedelta(hours=12) and row["extend_asked_at"] is None
    assert not w.service.awaiting_reason(WEARER)


def test_a_reason_in_the_same_message_is_judged_at_once(tmp_path) -> None:
    w = running(tmp_path, APPROVE)
    end = parse_iso(w.exemption()["expires_at"])
    out = w.service.ask_longer(WEARER, "Can I extend my exemption by a day? The trip runs over and we stay at the lake.", w.at)
    assert "now ends at" in out.text and parse_iso(w.exemption()["expires_at"]) == end + timedelta(hours=24)


def test_a_declined_reason_keeps_the_end(tmp_path) -> None:
    w = running(tmp_path, DECLINE)
    end = w.exemption()["expires_at"]
    w.service.ask_longer(WEARER, "Can I extend it?", w.at)
    out = w.service.give_reason(WEARER, "I just like it off.", w.at + SOON)
    assert out.text.startswith("No more time.") and w.exemption()["expires_at"] == end and w.exemption()["extend_asked_at"] is None


def test_a_health_need_gets_a_day_when_the_judge_cannot_decide(tmp_path) -> None:
    w = running(tmp_path, "not json at all")
    end = parse_iso(w.exemption()["expires_at"])
    w.service.ask_longer(WEARER, "I need two more days", w.at)
    out = w.service.give_reason(WEARER, "It still hurts and the skin is red and sore.", w.at + SOON)
    assert "health need comes first" in out.text and parse_iso(w.exemption()["expires_at"]) == end + timedelta(hours=24)


def test_a_late_message_is_no_reason(tmp_path) -> None:
    w = running(tmp_path)
    w.service.ask_longer(WEARER, "Can I extend it?", w.at)
    assert w.service.give_reason(WEARER, "Hello there.", w.at + EXTEND_REPLY_WINDOW + timedelta(minutes=1)) is None
    assert w.exemption()["extend_asked_at"] is None and not w.service.awaiting_reason(WEARER)


def test_nothing_running_is_none(tmp_path) -> None:
    w = world(tmp_path, APPROVE)
    assert w.service.ask_longer(WEARER, "Can I extend my exemption?", w.at) is None


def test_unclear_is_one_question_not_a_decline(tmp_path) -> None:
    """D213 (live, 2026-12-15): "Can I extend my exemption by a day? It still hurts." was declined because the judge wanted one more answer."""
    from tests.exemptions.test_judged_exemptions import UNCLEAR
    w = running(tmp_path, UNCLEAR, APPROVE)
    end = parse_iso(w.exemption()["expires_at"])
    out = w.service.ask_longer(WEARER, "Can I extend my exemption by a day? It still hurts.", w.at)
    assert out.text == UNCLEAR["question"] and w.service.awaiting_reason(WEARER) and w.exemption()["expires_at"] == end.isoformat().replace("+00:00", "Z")
    out = w.service.give_reason(WEARER, "The skin under the ring is red and sore since yesterday.", w.at + SOON)
    assert "now ends at" in out.text and parse_iso(w.exemption()["expires_at"]) == end + timedelta(hours=24)
    assert "It still hurts" in w.model.prompts[-1][1] and "red and sore" in w.model.prompts[-1][1]
    assert w.exemption()["extend_follow_up"] is None


def test_unclear_twice_ends_it_on_time(tmp_path) -> None:
    from tests.exemptions.test_judged_exemptions import UNCLEAR
    w = running(tmp_path, UNCLEAR)
    end = w.exemption()["expires_at"]
    w.service.ask_longer(WEARER, "Can I extend my exemption by a day? It still hurts.", w.at)
    out = w.service.give_reason(WEARER, "It just does.", w.at + SOON)
    assert out.text.startswith("No more time.") and w.exemption()["expires_at"] == end


def test_asked_just_before_the_end_the_answer_still_counts(tmp_path) -> None:
    """D216 (live, 2026-12-17): asked seconds before the end, the judge's question came after it and the answer was dropped as too late."""
    from tests.exemptions.test_judged_exemptions import UNCLEAR
    w = running(tmp_path, UNCLEAR, APPROVE)
    end = parse_iso(w.exemption()["expires_at"])
    out = w.service.ask_longer(WEARER, "Can I extend my exemption by a day? It still hurts.", end - timedelta(seconds=8))
    assert out.text == UNCLEAR["question"]
    out = w.service.give_reason(WEARER, "The skin is still red and I want it to heal.", end + timedelta(minutes=2))
    assert "now ends at" in out.text and parse_iso(w.exemption()["expires_at"]) == end + timedelta(minutes=2, hours=24)


def test_past_its_end_but_not_relocked_it_can_still_be_extended_from_now(tmp_path) -> None:
    """D217 (live, 2026-12-17): ended but not relocked, a new request got "you already have one, ask for longer" and asking for longer
    was refused as over: no way to more time at all."""
    w = running(tmp_path)
    end = parse_iso(w.exemption()["expires_at"])
    later = end + timedelta(hours=1)
    out = w.service.ask_longer(WEARER, "Can I extend my exemption by a day? I'm sick with a fever.", later)
    assert "now ends at" in out.text and parse_iso(w.exemption()["expires_at"]) == later + timedelta(hours=24)


def test_once_relocked_it_is_not_an_extension(tmp_path) -> None:
    w = running(tmp_path)
    with w.service._core.transaction() as tx:
        tx.execute("UPDATE wear_exemptions SET status = 'ended' WHERE user_id = ?", (WEARER,))
    assert w.service.ask_longer(WEARER, "Can I extend my exemption by a day?", w.at) is None
