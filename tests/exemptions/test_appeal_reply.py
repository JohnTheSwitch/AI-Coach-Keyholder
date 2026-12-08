"""D143 (owner, 2026-12-08: "Both within 30 minutes plus the button"). Live, 05:28: the sport event was declined, his next message "It would
be seen under the clothes" went to the model, and the "people could see it" rule never saw it."""

from __future__ import annotations

from datetime import timedelta

from exemptions.service import APPEAL_REPLY_WINDOW
from tests.exemptions.test_exemptions import WEARER, WEARER_DISCORD
from tests.exemptions.test_judged_exemptions import APPROVE, DECLINE, ask, world


def _declined(w):
    ask(w, category="work_school", hours=24)
    out = w.service.give_reason(WEARER, "I have a sport event today.", w.at)
    assert out.text.startswith("Declined.") and [a.label for a in out.actions] == ["Add a reason"]
    return out.actions[0].action_id.split(":")[2]


def _reply(w, text, at):
    return w.service.give_reason(WEARER, text, at) if w.service.awaiting_reason(WEARER) else None


def test_the_next_message_within_30_minutes_is_the_appeal_and_the_private_rule_sees_it(tmp_path) -> None:
    w = world(tmp_path, DECLINE)
    _declined(w)
    out = _reply(w, "It would be seen under the clothes", w.at + timedelta(minutes=1))
    row = w.q("SELECT * FROM wear_exemptions WHERE status = 'approved'")[0]
    assert "stays private" in out.text and row["decided_by"] == "private" and row["category"] == "work_school"
    assert len(w.model.prompts) == 1                                   # approved by code, no second model call


def test_a_message_after_30_minutes_is_handled_as_usual(tmp_path) -> None:
    w = world(tmp_path, DECLINE)
    _declined(w)
    assert _reply(w, "Anyway, how was your day?", w.at + APPEAL_REPLY_WINDOW + timedelta(minutes=1)) is None
    assert w.q("SELECT 1 FROM wear_exemptions WHERE status = 'draft'") == [] and not w.service.awaiting_reason(WEARER)


def test_the_button_opens_it_again_later(tmp_path) -> None:
    w = world(tmp_path, DECLINE, APPROVE)
    ident = _declined(w)
    later = w.at + timedelta(minutes=50)
    assert "next message" in w.dm.press(discord_user_id=WEARER_DISCORD, action="reason", ident=ident).text     # the button is routed
    assert "next message" in w.service.arm_appeal(WEARER, ident, later).text                                   # pressed 50 min later
    out = _reply(w, "It's a school tournament and the coach checks our kit.", later + timedelta(minutes=5))
    assert w.q("SELECT status FROM wear_exemptions WHERE id = ?", (ident,))[0]["status"] == "approved" and len(w.model.prompts) == 2
    assert "appeal" in w.model.prompts[1][1].lower() or "sport event" in w.model.prompts[1][1]      # the judge sees what was declined
    assert out is not None


def test_one_appeal_only_and_a_new_request_replaces_the_draft(tmp_path) -> None:
    w = world(tmp_path, DECLINE)
    _declined(w)
    second = _reply(w, "There's also a team photo after the match.", w.at + timedelta(minutes=2))
    assert second.text.startswith("Declined.") and [a.label for a in second.actions] != ["Add a reason"]
    assert w.q("SELECT 1 FROM wear_exemptions WHERE status = 'draft'") == []
    w2 = world(tmp_path / "b", DECLINE)
    _declined(w2)
    w2.service.start(WEARER, w2.at)                                    # asking again the usual way still works
    assert len(w2.q("SELECT 1 FROM wear_exemptions WHERE status = 'draft' AND appeal_of IS NULL")) == 1
