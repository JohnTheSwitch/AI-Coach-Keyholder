"""Owner, 2026-11-29 ("Token and incident"): coming while locked, owned up, costs 1 token and counts as an incident (softened: self-disclosed).
Offered as a card only while locked; only his "Yes" decides; a withdrawn incident gives the token back. No network."""

from __future__ import annotations

from datetime import timedelta

from infractions.self_report import is_caged_orgasm_confession, is_hygiene_confession
from infractions.signals import RULE_GROUPS, SignalKind
from lines.service import sentence_for
from penalty_engine.repository import WARNING_ONLY_RULE_GROUPS
from release_engine.caged import charge_in_transaction, refund_in_transaction
from release_engine.ledger import balance
from system.self_report_wiring import make_self_reports, offer_tonight_once
from tests.lines.test_lines import NOW, core as make_core, rows


def test_the_words() -> None:
    for said in ("I just made myself cum in the cage.", "I came in the cage last night", "udělal jsem se v kleci", "I accidentally leaked"):
        assert is_caged_orgasm_confession(said), said
    for said in ("Can I cum?", "I want to cum so badly", "I came home late", "I edged during my hygiene opening"):
        assert not is_caged_orgasm_confession(said), said
    assert is_hygiene_confession("I came during my hygiene opening") and not is_caged_orgasm_confession("I came during my hygiene opening")


def test_it_is_an_incident_that_can_escalate_with_lines() -> None:
    assert RULE_GROUPS[SignalKind.CAGED_ORGASM] == "CAGED_ORGASM" and "CAGED_ORGASM" not in WARNING_ONLY_RULE_GROUPS
    assert sentence_for("CAGED_ORGASM") == "I do not cum without my keyholder's permission."


class Signals:
    def __init__(self) -> None:
        self.offers = []

    def offer_self_report(self, **kw):
        self.offers.append(kw)
        return "sig-1"

    def has_signal_of_kind(self, user_id, kind):
        return bool(self.offers)


def test_offered_only_while_locked() -> None:
    signals = Signals()
    released = {"now": False}
    offer, check = make_self_reports(signals, hygiene_domain="hygiene", routine_domain="routine", released_now=lambda now: released["now"])
    card = offer("u", "I just made myself cum in the cage.", NOW)
    assert card is not None and "came while locked" in card[0] and signals.offers[0]["kind"] is SignalKind.CAGED_ORGASM
    assert check("I just made myself cum in the cage.")
    released["now"] = True                                           # open for an exemption, a hygiene or partner opening, or a release
    assert offer("u", "I came", NOW) is None and len(signals.offers) == 1


def test_the_confirmed_incident_costs_a_token_and_a_withdrawal_gives_it_back(tmp_path) -> None:
    core = make_core(tmp_path)
    with core.transaction() as tx:
        assert charge_in_transaction(tx, user_id="u", incident_id="i1", now=NOW) is not None
        assert charge_in_transaction(tx, user_id="u", incident_id="i1", now=NOW) is None         # once
        assert balance(tx, "u") == -1                                                             # a consequence may go negative
        assert refund_in_transaction(tx, incident_id="i1", now=NOW + timedelta(hours=1)) is not None
        assert balance(tx, "u") == 0


def test_the_owned_card_counts_as_caged_orgasm(tmp_path) -> None:
    from tests.infractions.test_detectors import World
    w = World(tmp_path)
    sid = w.signals.offer_self_report(user_id="u", statement="I came", trust_domain="routine", now=NOW, kind=SignalKind.CAGED_ORGASM)
    reply = w.signals.press(user_id="u", signal_id=sid, action="own", now=NOW)
    assert "costs a token" in reply.text
    assert rows(w.core, "SELECT kind, status, rule_group_id FROM infraction_signals") == [
        {"kind": "caged_orgasm", "status": "decided", "rule_group_id": "CAGED_ORGASM"}]
    assert offer_tonight_once(w.signals, w.core, user_id="u", routine_domain="routine", statement="x", said_at=NOW, now=NOW) is None   # never twice


def test_the_owned_card_counts_after_two_hours(tmp_path) -> None:
    """Live, 2026-11-30: confirming it crashed every pass (a hygiene window was looked up for it), so it never counted and no token was taken."""
    from tests.infractions.test_detectors import DOMAIN, USER, World
    w = World(tmp_path)
    sid = w.signals.offer_self_report(user_id=USER, statement="I came", trust_domain=DOMAIN, now=NOW, kind=SignalKind.CAGED_ORGASM)
    w.signals.press(user_id=USER, signal_id=sid, action="own", now=NOW)
    w.advance(NOW + timedelta(hours=3))
    assert rows(w.core, "SELECT status FROM infraction_signals WHERE id = ?", sid) == [{"status": "confirmed"}]


def test_two_tokens_when_a_penalty_window_was_already_running(tmp_path) -> None:
    """Owner, 2026-12-01: "it should take two tokens when it is in penalty window, same as partner release taking two in pw"."""
    from release_engine.caged import caged_cost
    assert caged_cost(None, NOW) == 1
    assert caged_cost(NOW - timedelta(hours=3), NOW) == 2
    assert caged_cost(NOW + timedelta(hours=2), NOW) == 1                 # the window his own incident opened does not count
    core = make_core(tmp_path)
    with core.transaction() as tx:
        charge_in_transaction(tx, user_id="u", incident_id="i2", now=NOW, cost=2)
        assert balance(tx, "u") == -2
        refund_in_transaction(tx, incident_id="i2", now=NOW + timedelta(hours=1))
        assert balance(tx, "u") == 0
