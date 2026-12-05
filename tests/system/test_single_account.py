"""D122 (owner, 2026-12-05: "other people installing this on their own pc can use their own chaster account and don't have to have a second
one"; he chose "Own account + permissions"). A real database, fake Chaster edges, no network."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from chaster.models import ChasterProviderObservation, ChasterProviderStatus, bot_holds
from chaster.self_lock import SelfLockCheck, check_self_lock, is_self_lock, wearer_may
from chaster_execution.models import TransportOutcome, TransportResult
from chaster_execution.single_account_check import SingleAccountCheck, get_bot_lock_actions, get_single_account_check
from infrastructure.clock import FrozenClock
from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso
from infractions.self_unfreeze import MATCH, SelfUnfreezeWatch, self_unfreezes
from system.keyholder_lock_source import KeyholderLockObservationSource, check_own_lock
from system.owner_lock import OwnerLockResolver
from system.single_account import apply

ROOT = Path(__file__).parent.parent.parent
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
LOCK, ME = "lock-1", "me-acct"


def grant(resource, wearer=("edit",), keyholder=("edit",)):
    return {"resource": resource, "category": "lock", "subjects": {"wearer": list(wearer), "keyholder": list(keyholder)}}


def self_lock(**kw):
    raw = {"_id": LOCK, "role": "wearer", "status": "locked", "isFrozen": False, "isTestLock": False, "keyholder": None,
           "user": {"_id": ME, "username": "me"}, "startDate": "2026-12-05T10:00:00.000Z",
           "permissions": {"preset": "custom", "grants": [grant("lock.freeze"), grant("lock.unfreeze"), grant("lock.extensions.edit")]},
           "extensions": [{"_id": "x1", "slug": "temporary-opening", "config": {"openingTime": 900, "penaltyTime": 0}, "mode": "non_cumulative",
                           "regularity": 604800, "isPartner": False}]}
    raw.update(kw)
    return raw


@pytest.fixture
def core(tmp_path):
    c = CoreDatabase(tmp_path / "t.db")
    with c.raw_connection() as conn:
        for path in sorted((ROOT / "database" / "migrations").glob("*.sql")):
            conn.executescript(path.read_text(encoding="utf-8"))
    return c


class Tokens:
    def call_with_token(self, user, *, now, operation):
        return operation("token")


# ---------------------------------------------------------------------------------------------------------------------- the pure checks

class TestTheLockContract:
    def test_a_self_lock_whose_wearer_may_freeze_and_unfreeze(self) -> None:
        assert check_self_lock(self_lock(), lock_id=LOCK) == SelfLockCheck.OK and is_self_lock(self_lock())

    @pytest.mark.parametrize("raw", [self_lock(role="keyholder"), self_lock(keyholder={"_id": "kh"}), self_lock(_id="other"), None, "x",
                                     {k: v for k, v in self_lock().items() if k != "keyholder"}])
    def test_not_his_own_self_lock(self, raw) -> None:
        assert check_self_lock(raw, lock_id=LOCK) == SelfLockCheck.NOT_SELF_LOCK

    @pytest.mark.parametrize("grants", [[grant("lock.freeze")], [grant("lock.unfreeze")], [grant("lock.freeze"), grant("lock.unfreeze")],
                                        [grant("lock.freeze", wearer=()), grant("lock.unfreeze"), grant("lock.extensions.edit")],
                                        [grant("lock.freeze", wearer=("view",)), grant("lock.unfreeze")], "odd", None])
    def test_the_wearer_must_hold_all_three(self, grants) -> None:
        raw = self_lock(permissions={"grants": grants})
        assert check_self_lock(raw, lock_id=LOCK) == SelfLockCheck.NO_PERMISSION
        assert not all(wearer_may(raw, r) for r in ("lock.freeze", "lock.unfreeze", "lock.extensions.edit"))

    def test_not_locked(self) -> None:
        assert check_self_lock(self_lock(status="unlocked"), lock_id=LOCK) == SelfLockCheck.NOT_LOCKED

    def test_who_the_bot_holds(self) -> None:
        base = dict(id="o", connection_id="w", provider="chaster", chaster_lock_id=LOCK, status=ChasterProviderStatus.LOCKED, fetched_at=NOW, created_at=NOW)
        assert bot_holds(ChasterProviderObservation(**base, has_keyholder=True))
        assert bot_holds(ChasterProviderObservation(**base, has_keyholder=False, self_controlled=True))
        assert not bot_holds(ChasterProviderObservation(**base, has_keyholder=False)) and not bot_holds(None)
        assert not bot_holds(ChasterProviderObservation(**base, has_keyholder=None, self_controlled=None))


# ---------------------------------------------------------------------------------------------------------------------- reading the lock

class Client:
    def __init__(self, locks):
        self.locks = locks

    def get_lock(self, *, access_token, lock_id):
        return next(dict(l) for l in self.locks if l["_id"] == lock_id)

    def list_active_locks(self, *, access_token):
        return [dict(l) for l in self.locks]


def source(core, client, single=True):
    return KeyholderLockObservationSource(core.db_path, core=core, lock_id=LOCK, wearer_user_id="w", keyholder_user_id="me", keyholder_tokens=Tokens(),
                                          lock_client=client, clock=FrozenClock(NOW), single_account=single)


class TestObservingHisSelfLock:
    def test_observed_as_a_self_lock_the_bot_controls(self, core) -> None:
        s = source(core, Client([self_lock(isFrozen=True)]))
        assert s.refresh(NOW) == "observed"
        obs = s.get_latest()
        assert obs.has_keyholder is False and obs.self_controlled is True and obs.is_frozen is True and bot_holds(obs)

    def test_without_the_permissions_nothing_acts(self, core) -> None:
        s = source(core, Client([self_lock(permissions={"grants": [grant("lock.freeze")]})]))
        assert s.refresh(NOW) == "mismatch" and s.get_latest() is None
        assert check_own_lock(self_lock(status="unlocked"), lock_id=LOCK) == "not_found"

    def test_a_keyholder_reading_is_never_taken_for_a_self_lock(self, core) -> None:
        kh = {"_id": LOCK, "role": "keyholder", "status": "locked", "isFrozen": True, "user": {"_id": ME}, "keyholder": {"_id": "kh"}}
        source(core, Client([kh]), single=False).refresh(NOW)
        assert source(core, Client([kh]), single=False).get_latest().has_keyholder is True
        assert source(core, Client([kh])).get_latest() is None

    def test_the_resolver_finds_his_newest_self_lock_only(self, core) -> None:
        told = []
        locks = [self_lock(_id="old", startDate="2026-12-01T00:00:00.000Z"), self_lock(_id="new"), self_lock(_id="test", isTestLock=True),
                 self_lock(_id="held", keyholder={"_id": "someone", "username": "x"}), self_lock(_id="open", status="unlocked")]
        r = OwnerLockResolver(core, owner_chaster_id=ME, keyholder_user_id="me", keyholder_tokens=Tokens(), lock_client=Client(locks),
                              clock=FrozenClock(NOW), notify=lambda k, t: told.append(k), single_account=True)
        assert r.current(NOW) == "new"
        assert any(k.startswith("owner_lock:held:held") for k in told) and any(k.startswith("owner_lock:several:") for k in told)

    def test_no_self_lock_means_known_unlocked(self, core) -> None:
        r = OwnerLockResolver(core, owner_chaster_id=ME, keyholder_user_id="me", keyholder_tokens=Tokens(), lock_client=Client([]),
                              clock=FrozenClock(NOW), single_account=True)
        assert r.current(NOW) is None and r.known_unlocked(NOW)


# ---------------------------------------------------------------------------------------------------------------------- the test-lock check

class Control:
    def __init__(self, halted=False):
        self.halted = halted

    def is_halted(self):
        return self.halted


class FlipTransport:
    def __init__(self, lock, outcome=TransportOutcome.OK):
        self.lock, self.outcome, self.calls = lock, outcome, []

    def set_frozen(self, *, lock_id, frozen):
        self.calls.append(frozen)
        if self.outcome is TransportOutcome.OK:
            self.lock["isFrozen"] = frozen
        return TransportResult(outcome=self.outcome, http_status=204)

    def set_extensions(self, *, lock_id, body):
        opening = next(e for e in body["extensions"] if e["slug"] == "temporary-opening")["config"]["openingTime"]
        self.calls.append(("ext", opening))
        outcome = self.ext_outcome
        if outcome is TransportOutcome.OK:
            next(e for e in self.lock["extensions"] if e["slug"] == "temporary-opening")["config"]["openingTime"] = opening
        return TransportResult(outcome=outcome, http_status=201)

    ext_outcome = TransportOutcome.OK


def checker(core, lock, *, transport=None, halted=False, account=ME):
    transport = transport or FlipTransport(lock)
    return SingleAccountCheck(core, control=Control(halted), transport=transport, read_lock=lambda _id: dict(lock), account_of=lambda: account,
                              owner_user_id="owner", account_user_id="owner", clock=FrozenClock(NOW)), transport


class TestTheTestLockCheck:
    def test_it_passes_and_leaves_the_lock_as_it_was(self, core) -> None:
        lock = self_lock(isTestLock=True, isFrozen=False)
        check, transport = checker(core, lock)
        result = check.run(actor="owner", lock_id=LOCK, confirmed=True)
        assert result.passed and transport.calls == [True, False, ("ext", 960), ("ext", 900)] and lock["isFrozen"] is False
        assert lock["extensions"][0]["config"]["openingTime"] == 900
        assert get_single_account_check(core, "owner", ME) == NOW and get_single_account_check(core, "owner", "another-acct") is None
        with core.transaction() as tx:
            row = tx.fetch_one("SELECT outcome, steps_json FROM single_account_checks")
            event = tx.fetch_one("SELECT event_type FROM domain_events WHERE event_type = 'chaster_execution.single_account_checked'")
        assert row["outcome"] == "passed" and len(json.loads(row["steps_json"])) == 9 and event is not None

    @pytest.mark.parametrize("lock,kw,why", [
        (self_lock(isTestLock=False), {}, "not a test lock"),
        (self_lock(isTestLock=True, keyholder={"_id": "kh"}), {}, "not your own self-lock"),
        (self_lock(isTestLock=True, permissions={"grants": []}), {}, "AND edit extensions"),
        (self_lock(isTestLock=True, extensions=[]), {}, "hygiene opening"),
        (self_lock(isTestLock=True), {"halted": True}, "halt"),
        (self_lock(isTestLock=True), {"account": None}, "chaster connect"),
    ])
    def test_refused_without_touching_the_lock(self, core, lock, kw, why) -> None:
        check, transport = checker(core, lock, **kw)
        result = check.run(actor="owner", lock_id=LOCK, confirmed=True)
        assert result.outcome == "refused" and why in result.detail and transport.calls == []
        assert get_single_account_check(core, "owner", ME) is None

    def test_only_the_owner_and_only_with_yes(self, core) -> None:
        check, transport = checker(core, self_lock(isTestLock=True))
        assert check.run(actor="someone", lock_id=LOCK, confirmed=True).outcome == "refused"
        assert check.run(actor="owner", lock_id=LOCK, confirmed=False).outcome == "refused" and transport.calls == []

    def test_chaster_refusing_the_wearer_fails_it(self, core) -> None:
        lock = self_lock(isTestLock=True)
        check, transport = checker(core, lock, transport=FlipTransport(lock, TransportOutcome.FORBIDDEN))
        result = check.run(actor="owner", lock_id=LOCK, confirmed=True)
        assert result.outcome == "failed" and "cannot work" in result.detail and transport.calls == [True]
        assert get_single_account_check(core, "owner", ME) is None


# ---------------------------------------------------------------------------------------------------------------------- the startup gate

def cfg(**kw):
    base = dict(chaster_single_account=True, owner_user_id="owner", chaster_execution_keyholder_user_id=None, owner_chaster_account_id=None,
                enable_multi_wearer=True, enable_chaster_messaging=True, enable_chaster_execution=True, enable_penalty_barrier=True,
                enable_extension_guard=True, single_account_verified=False)
    base.update(kw)
    return SimpleNamespace(**base)


class Connections:
    def __init__(self, account=ME):
        self.account = account

    def get(self, user_id):
        return SimpleNamespace(chaster_account_id=self.account) if self.account else None


class TestTheGate:
    def test_before_the_check_lock_actions_stay_off(self, core) -> None:
        config = cfg()
        notes = apply(config, core, Connections())
        assert config.chaster_execution_keyholder_user_id == "owner" and config.owner_chaster_account_id == ME
        assert not config.enable_chaster_execution and not config.enable_penalty_barrier and not config.enable_extension_guard
        assert not config.enable_multi_wearer and not config.enable_chaster_messaging and not config.single_account_verified
        assert any("single-account-check" in n and "NOT active" in n for n in notes)

    def test_after_a_passed_check_they_are_on(self, core) -> None:
        checker(core, self_lock(isTestLock=True))[0].run(actor="owner", lock_id=LOCK, confirmed=True)
        config = cfg()
        apply(config, core, Connections())
        assert config.single_account_verified and config.enable_chaster_execution and config.enable_penalty_barrier

    def test_another_connected_account_needs_its_own_check(self, core) -> None:
        checker(core, self_lock(isTestLock=True))[0].run(actor="owner", lock_id=LOCK, confirmed=True)
        config = cfg()
        apply(config, core, Connections("someone-else"))
        assert not config.single_account_verified and not config.enable_chaster_execution

    def test_a_mismatched_owner_account_keeps_them_off(self, core) -> None:
        checker(core, self_lock(isTestLock=True))[0].run(actor="owner", lock_id=LOCK, confirmed=True)
        config = cfg(owner_chaster_account_id="not-me")
        assert any("OWNER_CHASTER_ACCOUNT_ID" in n for n in apply(config, core, Connections())) and not config.enable_chaster_execution

    def test_two_accounts_unchanged_but_a_wrong_setup_is_named(self, core) -> None:
        config = cfg(chaster_single_account=False, chaster_execution_keyholder_user_id="owner", owner_chaster_account_id=ME)
        notes = apply(config, core, Connections())
        assert config.enable_chaster_execution and config.enable_multi_wearer and any("CHASTER_SINGLE_ACCOUNT" in n for n in notes)
        assert apply(cfg(chaster_single_account=False, owner_chaster_account_id="other"), core, Connections()) == []


# ---------------------------------------------------------------------------------------------------------------------- self-unfreezes

def entry(at, *, kind="lock_unfrozen", role="wearer", entry_id=None):
    return {"_id": entry_id or f"e-{at:%H%M}", "type": kind, "role": role, "createdAt": iso(at)}


class TestSelfUnfreezes:
    def test_his_unfreeze_under_the_bots_barrier(self) -> None:
        actions = [(NOW - timedelta(hours=5), "freeze")]
        assert self_unfreezes([entry(NOW - timedelta(hours=1))], actions) == [("e-1100", NOW - timedelta(hours=1))]

    def test_not_counted(self) -> None:
        actions = [(NOW - timedelta(hours=5), "freeze"), (NOW - timedelta(hours=2, minutes=1), "unfreeze")]
        history = [entry(NOW - timedelta(hours=2)),                                   # the bot's own unfreeze (a minute apart)
                   entry(NOW - timedelta(hours=1)),                                   # after the bot's release: its barrier was down
                   entry(NOW - timedelta(hours=6)),                                   # before the bot ever froze it
                   entry(NOW - timedelta(hours=4), role="keyholder"), entry(NOW - timedelta(hours=4), role="extension"),
                   entry(NOW - timedelta(hours=4), kind="lock_frozen"), {"type": "lock_unfrozen"}, "x"]
        assert self_unfreezes(history, actions) == []

    def test_a_bot_unfreeze_just_after_chasters_time_is_still_the_bots(self) -> None:
        actions = [(NOW - timedelta(hours=5), "freeze"), (NOW - timedelta(hours=1) + MATCH - timedelta(seconds=5), "unfreeze")]
        assert self_unfreezes([entry(NOW - timedelta(hours=1))], actions) == []

    def test_the_watch_asks_once_per_unfreeze(self, core) -> None:
        from infractions.excuses import Excuses
        from infractions.judge import ExplanationJudge
        from infractions.signals import InfractionSignals
        signals = InfractionSignals(core.db_path, core=core, excuses=Excuses(core), judge=ExplanationJudge(None),
                                    register_incident=lambda s, n: None, confirm_incident=lambda *a, **k: None)
        watch = SelfUnfreezeWatch(user_id="owner", trust_domain="honesty", signals=signals, lock_of=lambda now: LOCK,
                                  read_history=lambda lock_id, now: [entry(NOW - timedelta(hours=1))],
                                  bot_actions=lambda since: [(NOW - timedelta(hours=5), "freeze")])
        watch.poll(NOW)
        watch.poll(NOW + timedelta(minutes=2))
        with core.transaction() as tx:
            rows = tx.fetch_all("SELECT kind, rule_group_id, window_start FROM infraction_signals")
            note = tx.fetch_one("SELECT text FROM notifications WHERE kind = 'infraction_wearer'")
        assert [r["kind"] for r in rows] == ["self_unfreeze"] and rows[0]["window_start"] and "did not do it" in note["text"]

    def test_the_bots_own_actions_are_read_from_every_path(self, core) -> None:
        with core.transaction() as tx:
            tx.execute("INSERT INTO manual_lock_actions (id, created_at, actor, lock_id, requested_frozen, outcome, http_status, updated_at) "
                       "VALUES ('m1', ?, 'owner', ?, 0, 'applied', 204, ?)", (iso(NOW - timedelta(hours=1)), LOCK, iso(NOW - timedelta(hours=1))))
            tx.execute("INSERT INTO manual_lock_actions (id, created_at, actor, lock_id, requested_frozen, outcome, http_status, updated_at) "
                       "VALUES ('m2', ?, 'owner', ?, 1, 'halted', NULL, ?)", (iso(NOW - timedelta(hours=1)), LOCK, iso(NOW - timedelta(hours=1))))
            tx.execute("INSERT INTO penalty_barrier_intents (id, penalty_window_id, action, reason, status, created_at, updated_at) "
                       "VALUES ('p1', 'w', 'freeze', 'window_started', 'executed', ?, ?)", (iso(NOW - timedelta(hours=3)), iso(NOW - timedelta(hours=3))))
        assert get_bot_lock_actions(core, NOW - timedelta(days=1)) == [(NOW - timedelta(hours=3), "freeze"), (NOW - timedelta(hours=1), "unfreeze")]


# ---------------------------------------------------------------------------------------------------------------------- the CLI and setup check

class TestTheCommand:
    @pytest.mark.parametrize("outcome,code", [("passed", 0), ("refused", 3), ("failed", 4)])
    def test_exit_codes_and_steps(self, outcome, code) -> None:
        import io

        from chaster_execution.single_account_check import CheckResult
        from cli.main import main
        seen = []

        class Check:
            def run(self, **kw):
                seen.append(kw)
                return CheckResult(outcome=outcome, detail="why", steps=("read: ok",))

        out = io.StringIO()
        assert main(["single-account-check", LOCK, "--owner-id", "owner", "--yes"], out=out, single_check_factory=Check) == code
        assert seen == [{"actor": "owner", "lock_id": LOCK, "confirmed": True}] and f"{outcome.upper()}: why" in out.getvalue() and "read: ok" in out.getvalue()


class TestTheSetupCheck:
    def _report(self, core, tmp_path, **kw):
        from cli.setup import render_report, setup_report
        with core.transaction() as tx:
            tx.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES ('owner', ?, ?)", (iso(NOW), iso(NOW)))
            tx.execute("INSERT INTO chaster_connections (user_id, chaster_account_id, chaster_username, encrypted_access_token, encrypted_refresh_token, "
                       "access_token_expires_at, refresh_token_expires_at, granted_scopes_json, connection_status, created_at, updated_at) "
                       "VALUES ('owner', ?, 'me', 'x', 'x', ?, ?, '[\"locks\"]', 'active', ?, ?)", (ME, iso(NOW), iso(NOW), iso(NOW), iso(NOW)))
        base = dict(discord_token="t", db_path=tmp_path / "t.db", owner_user_id="owner", chaster_client_id="c", chaster_client_secret="s",
                    chaster_token_encryption_key="k", chaster_oauth_scopes="locks", chaster_execution_keyholder_user_id=None, release_lock_id="auto",
                    penalty_freeze_lock_id=None, exemption_lock_id=None, owner_chaster_account_id=None, check_in_trust_domain="routine",
                    daily_evaluation_trust_domain="routine", hygiene_trust_domain="hygiene", lock_claim_trust_domain="routine",
                    peer_review_trust_domain="routine", app_timezone="UTC", holiday_country="", chaster_single_account=True)
        base.update(kw)
        return render_report(setup_report(SimpleNamespace(**base), core))

    def test_it_names_the_check_until_it_passes(self, core, tmp_path) -> None:
        text = self._report(core, tmp_path)
        assert "single-account mode" in text and "Your Chaster connection" in text and "single-account-check" in text
        assert "CHASTER_EXECUTION_KEYHOLDER_USER_ID" not in text and "needed for `auto`" not in text
        checker(core, self_lock(isTestLock=True))[0].run(actor="owner", lock_id=LOCK, confirmed=True)
        assert "passed 2026-12-05" in self._report_again(core, tmp_path)

    def _report_again(self, core, tmp_path):
        from cli.setup import render_report, setup_report
        cfg = SimpleNamespace(discord_token="t", db_path=tmp_path / "t.db", owner_user_id="owner", chaster_client_id="c", chaster_client_secret="s",
                              chaster_token_encryption_key="k", chaster_oauth_scopes="locks", chaster_execution_keyholder_user_id=None,
                              release_lock_id=None, penalty_freeze_lock_id=None, exemption_lock_id=None, owner_chaster_account_id="not-me",
                              check_in_trust_domain="routine", daily_evaluation_trust_domain="routine", hygiene_trust_domain="hygiene",
                              lock_claim_trust_domain="routine", peer_review_trust_domain="routine", app_timezone="UTC", holiday_country="",
                              chaster_single_account=True)
        text = render_report(setup_report(cfg, core))
        assert "is not the connected account" in text
        return text


class TestTheExtensionProof:
    """D123: the check also edits the test lock's extensions through his own account."""

    def test_chaster_refusing_the_extension_edit_fails_it(self, core) -> None:
        lock = self_lock(isTestLock=True)
        transport = FlipTransport(lock)
        transport.ext_outcome = TransportOutcome.FORBIDDEN
        check, _ = checker(core, lock, transport=transport)
        result = check.run(actor="owner", lock_id=LOCK, confirmed=True)
        assert result.outcome == "failed" and "cannot work" in result.detail and transport.calls == [True, False, ("ext", 960)]
        assert get_single_account_check(core, "owner", ME) is None

    def test_an_edit_that_does_not_show_fails_it(self, core) -> None:
        lock = self_lock(isTestLock=True)
        transport = FlipTransport(lock)
        transport.set_extensions = lambda *, lock_id, body: TransportResult(outcome=TransportOutcome.OK, http_status=201)   # 201, ignored
        check, _ = checker(core, lock, transport=transport)
        assert "did not read as changed" in check.run(actor="owner", lock_id=LOCK, confirmed=True).detail
