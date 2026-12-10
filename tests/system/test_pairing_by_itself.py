"""D158 (owner, 2026-12-10: "I don't wanna text him to do anything. Just make sure the system does it on it's own"): a wearer's lock is paired
without anybody's command, only when Chaster proves it is theirs. No network."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from infrastructure.clock import FrozenClock
from system.lock_pairing import LockPairingService, PairOutcome
from system.owner_lock import RESOLVE_EVERY, OwnerLockResolver
from tests.lines.test_lines import core
from tests.system.test_managed_locks_e4 import Tokens, kh_connections
from tests.system.test_owner_lock import ME, NOW

ACCOUNT, OTHER = "a1b2c3d4e5f6a7b8c9d0e1f2", "b1b2c3d4e5f6a7b8c9d0e1f2"
LOCK, NEWER = "c1b2c3d4e5f6a7b8c9d0e1f2", "d1b2c3d4e5f6a7b8c9d0e1f2"


def raw(lock_id=LOCK, wearer=ACCOUNT, start="2026-11-13T19:00:00.000Z", test=False):
    from tests.system.test_managed_locks_e4 import BOT
    return {"_id": lock_id, "status": "locked", "isTestLock": test, "isFrozen": False, "startDate": start, "title": "Their lock",
            "user": {"_id": wearer, "username": f"user-{wearer[:2]}"}, "keyholder": {"_id": BOT, "username": "kh"}}


class Chaster:
    def __init__(self, *locks):
        self.locks = list(locks)

    def search_keyholder_locks(self, *, access_token, status="locked"):
        return list(self.locks)


@pytest.fixture
def w(tmp_path):
    from tests.system.test_tenant_factory import World
    reg = World(tmp_path).platform.registry
    tenant = reg.invite_chaster(display_name="Rowan", chaster_account_id=ACCOUNT, invited_by="owner", now=NOW)
    reg.accept_chaster(chaster_account_id=ACCOUNT, now=NOW)
    chaster, told = Chaster(raw()), []
    pairing = LockPairingService(registry=reg, lock_client=chaster, keyholder_tokens=Tokens(), keyholder_connections=kh_connections(), keyholder_user_id="bot",
                                 clock=FrozenClock(NOW), wearer_account_of=lambda _t: None)
    folder = tmp_path / "owner"
    folder.mkdir()
    resolver = OwnerLockResolver(core(folder), owner_chaster_id=ME, keyholder_user_id="bot", keyholder_tokens=Tokens(), lock_client=chaster,
                                 clock=FrozenClock(NOW), notify=lambda key, text: told.append((key, text)))
    resolver.wearer_of, resolver.pair_proven = reg.find_by_chaster_account, pairing.pair_proven
    return SimpleNamespace(reg=reg, id=tenant.id, chaster=chaster, pairing=pairing, resolver=resolver, told=told, passes=0)


def look(w):
    w.passes += 1
    w.resolver.current(NOW + w.passes * RESOLVE_EVERY)
    return w.reg.get(w.id)


class TestTheirOwnLock:
    def test_it_is_paired_and_confirmed_by_itself_and_the_owner_is_told_once(self, w) -> None:
        tenant = look(w)
        assert tenant.lock_ready and tenant.lock_id == LOCK and tenant.chaster_account_id == ACCOUNT
        look(w)
        assert [k for k, _t in w.told] == [f"owner_lock:paired:{LOCK}"] and "don't have to confirm" in w.told[0][1]
        assert w.reg.get_pairing_actor(w.id) == "wearer_chaster_account"

    def test_before_they_accept_nothing_is_paired(self, tmp_path, w) -> None:
        w.reg.invite_chaster(display_name="Kit", chaster_account_id=OTHER, invited_by="owner", now=NOW)
        w.chaster.locks = [raw(wearer=OTHER)]
        look(w)
        assert w.reg.find_by_chaster_account(OTHER).lock_id is None and w.told[0][0] == f"owner_lock:invited:{LOCK}"

    def test_a_strangers_lock_is_never_paired(self, w) -> None:
        w.chaster.locks = [raw(wearer=OTHER)]
        assert look(w).lock_id is None and w.told[0][0] == f"owner_lock:foreign:{LOCK}"

    def test_a_rejected_lock_stays_unpaired_and_they_stay_known(self, w) -> None:
        look(w)
        assert w.pairing.reject_by_wearer(w.reg.get(w.id))
        tenant = look(w)
        assert tenant.lock_id is None and w.told[-1][0] == f"owner_lock:unpaired:{LOCK}"
        assert w.reg.find_by_chaster_account(ACCOUNT).id == w.id                       # `halt` and `leave` still reach them (was lost before)

    def test_a_new_lock_replaces_one_that_ended_never_one_still_held(self, w) -> None:
        look(w)
        w.chaster.locks = [raw(), raw(NEWER, start="2026-11-14T19:00:00.000Z")]
        assert look(w).lock_id == LOCK
        w.chaster.locks = [raw(NEWER, start="2026-11-14T19:00:00.000Z")]
        assert look(w).lock_id == NEWER and w.reg.get(w.id).lock_ready

    def test_of_two_the_newest_and_never_a_test_lock(self, w) -> None:
        w.chaster.locks = [raw(), raw(NEWER, start="2026-11-14T19:00:00.000Z", test=True)]
        assert look(w).lock_id == LOCK

    def test_the_owners_command_cannot_swap_who_they_are(self, w) -> None:
        w.chaster.locks = [raw(wearer=OTHER)]
        assert w.pairing.pair(w.id, LOCK, actor="owner").outcome is PairOutcome.SOMEONE_ELSES
        assert w.reg.get(w.id).chaster_account_id == ACCOUNT


class TestADiscordWearer:
    def test_only_their_own_connected_account_is_a_proof(self, tmp_path) -> None:
        from tests.system.test_tenant_factory import World
        world = World(tmp_path)
        tenant = world.wearer("Alex", "2000002")
        account = {"is": None}
        pairing = LockPairingService(registry=world.platform.registry, lock_client=Chaster(raw()), keyholder_tokens=Tokens(),
                                     keyholder_connections=kh_connections(), keyholder_user_id="bot", clock=FrozenClock(NOW),
                                     wearer_account_of=lambda _t: account["is"])
        assert pairing.pair_proven(tenant.id, LOCK, ACCOUNT) is None and world.platform.registry.get(tenant.id).lock_id is None
        account["is"] = ACCOUNT
        assert pairing.pair_proven(tenant.id, LOCK, ACCOUNT).outcome is PairOutcome.PAIRED_CONFIRMED


class TestTheyAreTold:
    def test_once_with_the_ways_to_stop_it(self, tmp_path) -> None:
        from tests.system.test_chaster_wearer_e2e import ACCOUNT as DASH, E2E
        e = E2E(tmp_path)
        tick = dict(e.runtime.extra_ticks)["lock pairing"]
        now = e.w.clock.now()
        assert tick(now) is False                                                     # nothing paired yet
        e.reg.pair_lock(e.tenant_id, lock_id=LOCK, chaster_account_id=DASH, actor="system", now=now)
        assert tick(now) is False                                                     # not confirmed yet
        e.reg.confirm_pairing(e.tenant_id, actor="wearer_chaster_account", now=now)
        assert tick(now) is True and tick(now + timedelta(minutes=1)) is False
        with e.runtime.core.transaction() as tx:
            [row] = tx.fetch_all("SELECT text FROM notifications WHERE kind = 'lock_pairing'")
        assert "`halt`" in row["text"] and "`reject lock`" in row["text"] and "emergency unlock" in row["text"]
        assert all("lock" not in step.lower() for step in e.runtime.application_service.next_steps.open_steps())


def test_the_bot_wires_it() -> None:
    from pathlib import Path
    bot = Path("bot/discord_bot.py").read_text(encoding="utf-8")
    assert "wiring.owner_lock.pair_proven = lock_pairing.pair_proven" in bot and "pairing=lock_pairing)" in bot
