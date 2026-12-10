"""D156 (live, 2026-12-10): the first invited person locked into the keyholder account's lock. The bot told the owner to release them, and his
photo check-ins, review watch, extension guard and review consent took their lock for his. Their `accept` could also be lost. No network."""

from __future__ import annotations

import pathlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from chaster.lock_directory import LockListing, own_locked_ids
from chaster.managed_locks import LockRole, parse_lock
from messaging.keyholder_inbox import KeyholderInboxWatch, invitation_answer
from tests.lines.test_lines import core
from tests.system.test_owner_lock import ME, NOW, OTHER, Client, lock, resolver

ROOT = pathlib.Path(__file__).resolve().parents[2]
BOT, GUEST = "kh-account", "a1b2c3d4e5f6a7b8c9d0e1f2"


def held(*raws) -> LockListing:
    return LockListing(keyholder_locks=tuple(parse_lock(r, LockRole.KEYHOLDER) for r in raws))


class TestWhichLocksAreHis:
    def test_only_the_ones_he_wears(self) -> None:
        listing = held(lock("mine"), lock("theirs", wearer=OTHER))
        assert own_locked_ids(listing, ME) == ["mine"]
        assert own_locked_ids(held(lock("theirs", wearer=OTHER)), ME) == []

    def test_a_lock_the_connected_account_wears_is_his(self) -> None:
        listing = LockListing(wearer_locks=(parse_lock(lock("worn"), LockRole.WEARER),), keyholder_locks=held(lock("theirs", wearer=OTHER)).keyholder_locks)
        assert own_locked_ids(listing, ME) == ["worn"]

    def test_without_a_configured_account_two_wearers_mean_nobody_can_tell(self) -> None:
        assert own_locked_ids(held(lock("a"), lock("b")), None) == ["a", "b"]
        assert own_locked_ids(held(lock("a"), lock("b", wearer=OTHER)), None) == []

    def test_an_ended_lock_is_left_out(self) -> None:
        assert own_locked_ids(held({**lock("a"), "status": "unlocked"}), ME) == []


class Connections:
    def get(self, _user):
        return SimpleNamespace(granted_scopes=("locks", "keyholder"), chaster_account_id=BOT)


class Locks(Client):
    def list_active_locks(self, *, access_token):
        return []


class TestHisServicesNeverReadTheirLock:
    @pytest.fixture
    def world(self, tmp_path):
        from tests.system.test_owner_lock import Tokens
        db = core(tmp_path)
        config = SimpleNamespace(db_path=db.db_path, owner_user_id="o", chaster_execution_keyholder_user_id="kh", owner_chaster_account_id=ME,
                                 enable_extension_guard=True, enable_peer_review_watch=True, peer_review_poll_seconds=600,
                                 peer_review_trust_domain="routine")
        parts = dict(token_manager=Tokens(), lock_client=Locks([lock("mine"), lock("theirs", wearer=OTHER)]), connections=Connections())
        return db, config, parts

    def test_the_extension_guard(self, world) -> None:
        from system.composition import build_extension_guard
        db, config, parts = world
        guard = build_extension_guard(config, db, notifications=None, **parts)
        assert guard._list(NOW)[0] == ["mine"]

    def test_the_review_watch(self, world, monkeypatch) -> None:
        from peer_review import wiring
        db, config, parts = world
        monkeypatch.setattr(wiring.TrustManager, "get_domain_state", lambda self, _d: object())
        watch = wiring.build_peer_review_watch(config, db, **parts).watch
        assert watch._list_lock_ids(NOW)[0] == ["mine"]

    def test_the_review_consent_overview(self, world) -> None:
        from system.review_consent_dm import build_review_consent_dm
        from infrastructure.clock import FrozenClock
        import inspect
        db, config, parts = world
        wanted = inspect.signature(build_review_consent_dm).parameters
        extra = {k: v for k, v in dict(clock=FrozenClock(NOW), owner_discord_id="1").items() if k in wanted}
        assert build_review_consent_dm(config, db, **parts, **extra)._list_lock_ids(NOW) == ["mine"]

    def test_nothing_takes_every_held_lock_for_his(self) -> None:
        """The photo check-ins in bot/discord_bot.py too. The CLI lists every lock on purpose: it only displays them."""
        found = [p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*.py") if p.relative_to(ROOT).parts[0] not in ("tests", "hive_mind_receiver")
                 and "wearer_locks + listing.keyholder_locks" in p.read_text(encoding="utf-8")]
        assert found == ["cli/main.py"]
        assert "own_locked_ids(directory.list_account_locks" in (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8")


def tenant(status, lock_id=None):
    return SimpleNamespace(id="tenant_rowan", display_name="Rowan", status=SimpleNamespace(value=status), lock_id=lock_id)


class TestWhatHeIsTold:
    def told(self, tmp_path, who):
        told = []
        r = resolver(core(tmp_path), Client([lock("mine"), lock("x", wearer=OTHER)]), told)
        r.wearer_of = who
        assert r.current(NOW) == "mine"
        r.current(NOW + timedelta(minutes=10))
        return told

    def test_an_invited_person_is_never_to_be_released(self, tmp_path) -> None:
        [(key, text)] = self.told(tmp_path, {OTHER: tenant("invited")}.get)
        assert key == "owner_lock:invited:x" and "Rowan" in text and "`accept`" in text and "elease" not in text

    def test_a_wearer_without_the_pairing_gets_the_next_step(self, tmp_path) -> None:
        [(key, text)] = self.told(tmp_path, {OTHER: tenant("active")}.get)
        assert key == "owner_lock:unpaired:x" and "tenants pair tenant_rowan x" in text

    def test_a_paired_wearer_is_no_news(self, tmp_path) -> None:
        assert self.told(tmp_path, {OTHER: tenant("active", "x")}.get) == []

    def test_a_person_nobody_invited(self, tmp_path) -> None:
        [(key, text)] = self.told(tmp_path, {}.get)
        assert key == "owner_lock:foreign:x" and "haven't invited" in text and "Release them" in text

    def test_a_failed_lookup_says_nothing_wrong(self, tmp_path) -> None:
        assert self.told(tmp_path, lambda _a: 1 / 0) == []

    def test_the_bot_wires_the_lookup(self) -> None:
        assert "owner_lock.wearer_of = platform.registry.find_by_chaster_account" in (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8")


INVITED = datetime(2026, 12, 10, 4, 31, tzinfo=timezone.utc)


class Chat:
    def __init__(self):
        self.messages, self.fail, self.reads = [], False, 0

    def say(self, sender, text, minute):
        at = INVITED + timedelta(minutes=minute)
        self.messages.append({"_id": f"m{len(self.messages)}", "type": "message", "user": sender, "message": text, "createdAt": at.isoformat()})

    def list_conversations(self, *, access_token, status="approved", limit=50):
        return [] if status == "pending" or not self.messages else [
            {"_id": "c", "status": "approved", "users": [{"_id": BOT}, {"_id": GUEST, "username": "Rowan"}], "lastMessage": self.messages[-1]}]

    def list_messages(self, *, access_token, conversation_id, limit=50):
        self.reads += 1
        if self.fail:
            raise RuntimeError("down")
        return list(reversed(self.messages))


class TestTheirAccept:
    @pytest.fixture
    def w(self, tmp_path):
        from tests.system.test_owner_lock import Tokens
        db, chat, got, told = core(tmp_path), Chat(), [], []
        status = {GUEST: "invited"}

        def make():
            watch = KeyholderInboxWatch(db, tokens=Tokens(), client=chat, keyholder_user_id="kh", own_account_id=lambda: BOT, owner_account_id=ME,
                                        notify=lambda key, text, *a: told.append(text))
            watch.tenant_status, watch.invited_since = status.get, lambda _a: INVITED

            def answer(account, _conversation, text):
                got.append(text)
                if invitation_answer(text) == "accept":
                    status[account] = "active"
            watch.on_invited = answer
            return watch

        watch = make()
        watch.run(NOW)                                                             # the baseline, before anything was written
        return SimpleNamespace(watch=watch, chat=chat, got=got, told=told, status=status, restart=make)

    def test_followed_by_another_message_within_the_minute(self, w) -> None:
        w.chat.say(BOT, "Hello, reply accept", 0.5)
        w.chat.say(GUEST, "`accept`", 1)
        w.chat.say(GUEST, "I joined the lock, Sir", 1.2)
        assert w.watch.run(NOW) == 0 and w.got == ["`accept`"] and w.told == []
        w.watch.run(NOW)
        assert w.got == ["`accept`"]

    def test_followed_by_one_written_from_the_keyholder_account(self, w) -> None:
        w.chat.say(GUEST, "accept", 1)
        w.chat.say(BOT, "Good boy", 1.2)
        w.watch.run(NOW)
        assert w.got == ["accept"]

    def test_one_missed_before_a_restart_is_found_after_it(self, w) -> None:
        w.chat.say(BOT, "Hello", 0.5)
        w.watch.run(NOW)
        w.chat.messages.insert(0, {"_id": "old", "type": "message", "user": GUEST, "message": "accept", "createdAt": (INVITED + timedelta(minutes=1)).isoformat()})
        w.watch.run(NOW)
        assert w.got == []                                                         # nothing changed: not read every minute
        again = w.restart()
        again.run(NOW)
        assert w.got == ["accept"]

    def test_one_from_before_the_invitation_is_no_consent(self, w) -> None:
        w.chat.say(GUEST, "accept", -5)
        w.chat.say(BOT, "Hello", 0.5)
        w.watch.run(NOW)
        assert w.got == []

    def test_the_last_answer_counts(self, w) -> None:
        w.chat.say(GUEST, "accept", 1)
        w.chat.say(GUEST, "decline", 1.2)
        w.watch.run(NOW)
        assert w.got == ["decline"]

    def test_a_question_is_answered_once_and_never_forwarded(self, w) -> None:
        w.chat.say(GUEST, "what happens if I accept?", 1)
        w.watch.run(NOW), w.watch.run(NOW)
        assert w.got == ["what happens if I accept?"] and w.told == []

    def test_a_failed_read_is_tried_again(self, w) -> None:
        w.chat.say(GUEST, "accept", 1)
        w.chat.fail = True
        w.watch.run(NOW)
        assert w.got == []
        w.chat.fail = False
        w.watch.run(NOW)
        assert w.got == ["accept"]

    @pytest.mark.parametrize("text, answer", [("Accept", "accept"), ("“accept”", "accept"), ("`decline`.", "decline"), ("I accept that", None), ("", None)])
    def test_what_counts_as_an_answer(self, text, answer) -> None:
        assert invitation_answer(text) == answer
