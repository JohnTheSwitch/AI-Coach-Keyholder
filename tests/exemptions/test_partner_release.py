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


# ---------------------------------------------------------------- D153: a free partner weekend (owner, 2026-12-09)

def weekend_service(core, opening=None):
    from zoneinfo import ZoneInfo
    s = service(core, opening)
    s.local_zone = ZoneInfo("America/New_York")
    return s


FRI_1659 = NOW + timedelta(days=2, hours=11, minutes=59)   # Fri 6 Nov 21:59 UTC = 16:59 in New York
FRI_1700 = FRI_1659 + timedelta(minutes=1)
SUN_2359 = FRI_1700 + timedelta(days=2, hours=6, minutes=59)
MON_0000 = SUN_2359 + timedelta(minutes=1)


def test_the_weekend_runs_from_friday_1700_to_sunday_night_in_their_own_time() -> None:
    from zoneinfo import ZoneInfo
    from exemptions.service import in_partner_weekend
    ny = ZoneInfo("America/New_York")
    assert [in_partner_weekend(t.astimezone(ny)) for t in (FRI_1659, FRI_1700, SUN_2359, MON_0000)] == [False, True, True, False]


def test_off_unless_the_owner_turns_it_on_and_then_free_on_the_weekend_only(tmp_path) -> None:
    from exemptions.service import get_partner_weekend, set_partner_weekend
    w = PipelineWorld(tmp_path)
    s = weekend_service(w.core)
    assert not get_partner_weekend(w.core, U) and "paid from your releases" in s.start_partner(U, FRI_1700).text
    set_partner_weekend(w.core, U, True, NOW)
    assert "It's your weekend, so this one is free." in s.start_partner(U, FRI_1700).text
    assert "paid from your releases" in s.start_partner(U, FRI_1659).text
    assert s.press_partner(U, 12, FRI_1700).text.startswith("Approved for 12 hours") and bal(w.core) == 0
    assert rows(w.core, "SELECT hours, in_penalty_window FROM partner_free_releases") == [{"hours": 12, "in_penalty_window": 0}]
    assert rows(w.core, "SELECT * FROM partner_releases") == []
    s.end_early(U, row_id(w.core), FRI_1700 + timedelta(hours=3))
    assert s.press_partner(U, 6, SUN_2359).text.startswith("Approved") and bal(w.core) == 0      # as often as asked on the weekend
    s.end_early(U, row_id(w.core), MON_0000 + timedelta(hours=1))
    assert s.press_partner(U, 3, MON_0000 + timedelta(hours=2)).text.startswith("Approved") and bal(w.core) == -1   # Monday: paid
    assert [r["cost"] for r in get_partner_releases(w.core, U, "2026-01-01", "2027-01-01")] == [0, 0, 1]
    set_partner_weekend(w.core, U, False, NOW)
    assert not get_partner_weekend(w.core, U)
    events = rows(w.core, "SELECT event_type FROM domain_events WHERE event_type = 'exemptions.partner_weekend_changed'")
    assert len(events) == 2


def test_a_penalty_window_never_takes_the_weekend_away(tmp_path) -> None:
    from exemptions.service import set_partner_weekend
    w = PipelineWorld(tmp_path)
    assert w.open_window() is not None
    set_partner_weekend(w.core, U, True, NOW)
    s = weekend_service(w.core, Opening())
    assert s.press_partner(U, 3, FRI_1700).text.startswith("Approved for 3 hours") and bal(w.core) == 0
    assert rows(w.core, "SELECT in_penalty_window FROM partner_free_releases") == [{"in_penalty_window": 1}]
    assert rows(w.core, "SELECT reason FROM freeze_periods") == [{"reason": FreezeReason.PARTNERED_INTIMACY_AUTHORIZATION.value}]


def test_without_their_time_zone_it_is_never_free(tmp_path) -> None:
    from exemptions.service import set_partner_weekend
    w = PipelineWorld(tmp_path)
    set_partner_weekend(w.core, U, True, NOW)
    assert service(w.core).partner_free(U, FRI_1700) is False


def test_the_owner_turns_it_on_for_one_wearer_from_the_cli(tmp_path, monkeypatch) -> None:
    import io
    import tenancy.registry
    from cli.main import _tenant_custom_tasks
    from exemptions.service import get_partner_weekend
    w = PipelineWorld(tmp_path)
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES ('bear', 'x', 'x')")
        tx.execute("INSERT INTO user_channel_identities (id, user_account_id, channel, external_id, created_at) VALUES ('i', 'bear', 'chaster', 'c1', 'x')")
    tenant = SimpleNamespace(id="tenant_bear", status=SimpleNamespace(value="active"), is_tenant_zero=False, discord_id=None, chaster_account_id="c1")
    services = SimpleNamespace(registry=SimpleNamespace(get=lambda _id: tenant), tenant_dir=tmp_path)
    monkeypatch.setattr(tenancy.registry, "resolve_db_path", lambda t, d: w.core.db_path)
    out = io.StringIO()
    args = SimpleNamespace(tenant_id="tenant_bear", tenant_command="partner-weekend", on=True, off=False, status=False)
    assert _tenant_custom_tasks(args, services, out, lambda: NOW) == 0
    assert "Free partner weekend for tenant_bear: on." in out.getvalue() and get_partner_weekend(w.core, "bear")
    args = SimpleNamespace(tenant_id="tenant_bear", tenant_command="partner-weekend", on=False, off=False, status=True)
    assert _tenant_custom_tasks(args, services, io.StringIO(), lambda: NOW) == 0 and get_partner_weekend(w.core, "bear")
