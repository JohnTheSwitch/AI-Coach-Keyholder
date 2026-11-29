"""Owner, 2026-11-29: a release with a partner (philosophy 4.4; activity_authorization_technical_design.md, its first slice). 1 token, or 2
during a Penalty Window, one advance allowed (the balance may go down to minus the cost); it opens for 3, 6 or 12 hours like an exemption;
code decides on his button; no limit beyond the cost; a Penalty Window pauses meanwhile with the partner reason. No network."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from exemptions.service import ExemptionService, get_partner_releases, is_partner_request
from penalty_engine.models import FreezeReason
from release_engine.ledger import LedgerEntryType, balance, insert_entry
from release_engine.partner import spend_in_transaction
from system.penalty_policy import make_penalty_engine
from tests.system.test_penalty_pipeline import NOW, World as PipelineWorld

U = "wearer"


class Opening:
    lock_id = "lock"

    def __init__(self) -> None:
        self.opened = []

    def open_for(self, hours):
        from chaster_execution.temporary_opening import OpeningOutcome, OpeningResult
        self.opened.append(hours)
        return OpeningResult(outcome=OpeningOutcome.OPENED)

    def status(self, *, opened_at):
        return None

    def restore(self, saved):
        return True


def service(core, opening=None):
    s = ExemptionService(core.db_path, core=core, owner_user_id=U, penalties=make_penalty_engine(core), opening=opening)
    s.partner_spend = lambda tx, user, cost, exemption_id, now: spend_in_transaction(tx, user_id=user, cost=cost, exemption_id=exemption_id, now=now)
    return s


def earn(core, n=1):
    with core.transaction() as tx:
        for _ in range(n):
            insert_entry(tx, user_id=U, delta=1, entry_type=LedgerEntryType.EARN, reason_code="test", now=NOW)


def bal(core):
    with core.transaction() as tx:
        return balance(tx, U)


def rows(core, sql, *args):
    with core.transaction() as tx:
        return [dict(r) for r in tx.fetch_all(sql, args)]


def test_the_words_that_offer_it() -> None:
    for said in ("partner release please", "Can I get a release with my girlfriend tonight?", "unlock for my date", "chci uvolnění s přítelkyní"):
        assert is_partner_request(said), said
    for said in ("release status", "my partner says hi", "When is my release?"):
        assert not is_partner_request(said), said


def test_one_token_and_one_advance_then_no_more(tmp_path) -> None:
    w = PipelineWorld(tmp_path)
    s = service(w.core)
    card = s.start_partner(U, NOW)
    assert [a.action_id for a in card.actions] == ["exemption:p3:new", "exemption:p6:new", "exemption:p12:new"]
    assert "partner" not in card.text.lower().replace("your partner", "")          # nothing asked or recorded about them
    reply = s.press_partner(U, 6, NOW)
    assert reply.text.startswith("Approved for 6 hours") and bal(w.core) == -1         # the advance
    row = rows(w.core, "SELECT status, decided_by, hours, kind FROM wear_exemptions")[0]
    assert row == {"status": "approved", "decided_by": "partner", "hours": 6, "kind": "exemption"}
    assert rows(w.core, "SELECT cost, in_penalty_window FROM partner_releases") == [{"cost": 1, "in_penalty_window": 0}]
    assert s.press_partner(U, 3, NOW).text.startswith("You already have an exemption running")
    s.end_early(U, row_id(w.core), NOW + timedelta(hours=1))
    reply = s.press_partner(U, 3, NOW + timedelta(hours=2))
    assert reply.text.startswith("Not possible right now") and bal(w.core) == -1      # no second advance
    assert len(rows(w.core, "SELECT * FROM wear_exemptions WHERE status = 'approved'")) == 0   # nothing opened, nothing half-written
    earn(w.core)                                                                      # the next token pays the advance back
    assert bal(w.core) == 0 and s.press_partner(U, 3, NOW + timedelta(hours=3)).text.startswith("Approved")
    assert [r["hours"] for r in get_partner_releases(w.core, U, "2026-01-01", "2027-01-01")] == [6, 3]


def row_id(core):
    return rows(core, "SELECT id FROM wear_exemptions ORDER BY created_at DESC LIMIT 1")[0]["id"]


def test_during_a_penalty_window_two_tokens_and_the_window_pauses_as_partnered_intimacy(tmp_path) -> None:
    w = PipelineWorld(tmp_path)
    window = w.open_window()
    assert window is not None
    earn(w.core)
    opening = Opening()
    s = service(w.core, opening)
    reply = s.press_partner(U, 3, NOW + timedelta(minutes=5))
    assert reply.text.startswith("Approved for 3 hours") and opening.opened == [3]
    assert bal(w.core) == -1                                                          # 1 - 2: may borrow up to 2
    assert rows(w.core, "SELECT cost, in_penalty_window FROM partner_releases") == [{"cost": 2, "in_penalty_window": 1}]
    freezes = rows(w.core, "SELECT reason, ended_at FROM freeze_periods")
    assert freezes == [{"reason": FreezeReason.PARTNERED_INTIMACY_AUTHORIZATION.value, "ended_at": None}]
    s._end(rows(w.core, "SELECT * FROM wear_exemptions")[0], NOW + timedelta(hours=2), "wearer_returned")
    assert rows(w.core, "SELECT ended_at IS NOT NULL AS ended FROM freeze_periods") == [{"ended": 1}]


def test_not_set_up_means_no_offer(tmp_path) -> None:
    w = PipelineWorld(tmp_path)
    s = ExemptionService(w.core.db_path, core=w.core, owner_user_id=U, penalties=make_penalty_engine(w.core))
    assert s.start_partner(U, NOW).text == "Releases with a partner aren't set up here."
