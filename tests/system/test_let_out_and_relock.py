"""D159 (owner, 2026-12-10): another wearer, from being locked to being let out and relocking, again and again: "that he can be unlocked (through using
hygiene opening in chaster, not unlocking the whole lock of course - same as wear exemption)". The real tenant runtime against a fake Chaster."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from chaster_execution.control import ExecutionControl
from chaster_execution.models import TransportOutcome, TransportResult
from chaster_execution.temporary_opening import LOCKED_EVENT
from infrastructure.time_format import iso, parse_iso
from release_engine.ledger import LedgerEntryType, balance, insert_entry
from release_engine.service import ProviderState
from tests.exemptions.test_exemption_opening import Chaster as Door
from tests.exemptions.test_exemption_opening import _config
from tests.system.test_chaster_wearer_e2e import ACCOUNT, E2E

EVENING = datetime(2026, 10, 17, 14, 0, tzinfo=timezone.utc)            # a Saturday: free time in every time zone used here
LOCK, NEWER = "lock-1", "lock-2"


class LiveDoor(Door):
    """The lock's hygiene opening: `send` opens it, `relock` is the wearer in Chaster."""

    def __init__(self, clock) -> None:
        super().__init__()
        self.clock, self.hours = clock, []

    def send(self, method, url, **kwargs):
        answer = super().send(method, url, **kwargs)
        if answer.status_code == 201:
            self.opened_at = iso(self.clock.now())
            self.hours.append(self.config.extension("temporary-opening").config["openingTime"] / 3600)
        return answer

    def relock(self) -> None:
        self.opened_at = None
        self.history = [*self.history, {"type": LOCKED_EVENT, "createdAt": iso(self.clock.now())}]


class Life(E2E):
    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path)
        self.frozen, self.sent, self.told = False, [], []
        self.door = LiveDoor(self.w.clock)
        rt = self.runtime
        self.service = rt.exemptions
        self.service.tell_owner = lambda key, text: self.told.append((key, text))
        opening = self.service._opening
        opening._reader = opening._transport = opening._tokens = opening._client = self.door
        opening._send = self.door.send
        rt.wiring.executor._transport = self
        rt.wiring.executor._get_scopes = lambda: ("locks", "keyholder")
        self.client = rt.lock_source._client
        self.show(LOCK)
        self.reg.pair_lock(self.tenant_id, lock_id=LOCK, chaster_account_id=ACCOUNT, actor="system", now=self.w.clock.now())
        self.reg.confirm_pairing(self.tenant_id, actor="wearer_chaster_account", now=self.w.clock.now())
        ExecutionControl(rt.db_path, core=rt.core).set_halted(False, reason="test", now=self.w.clock.now())
        rt.wiring.release_task.release_earned = None                    # how a release is earned has its own tests
        rt.wiring.release_task.notifier = None                          # ... and so has the check-in before it

    # ---- Chaster
    def show(self, lock_id, *, held=True) -> None:
        self.client.keyholder_locks = [{
            "_id": lock_id, "title": "Lock", "status": "locked", "isFrozen": self.frozen, "frozenAt": iso(self.w.clock.now()) if self.frozen else None,
            "endDate": "2026-10-12T10:00:00.000Z", "user": {"_id": ACCOUNT, "username": "dash"}, "keyholder": {"_id": "bot-acc", "username": "kh"}}] if held else []

    def set_frozen(self, *, lock_id, frozen):
        self.sent.append((lock_id, "freeze" if frozen else "unfreeze"))
        self.frozen = frozen
        self.show(lock_id)
        return TransportResult(outcome=TransportOutcome.OK, http_status=204)

    # ---- time
    def live(self, minutes=1) -> None:
        """Every minute for a short while, else every five minutes."""
        step = 1 if minutes < 10 else 5
        for _ in range(0, minutes, step):
            self.w.clock.advance(timedelta(minutes=step))
            self.runtime.cycle()
            self.start_offered()

    def start_offered(self) -> None:
        """D279: a due release is offered; this wearer starts it at once, with the button."""
        offers, now = self.runtime.wiring.release_task.offers, self.w.clock.now()
        if offers.waiting(now):
            self.runtime.dm_actions["release"].press(discord_user_id=f"internal:{self.runtime.wearer_user_id}", action="start", ident=offers.current()["id"])
            self.runtime.cycle()

    def to(self, moment) -> None:
        self.w.clock.set(moment)

    # ---- the wearer
    def q(self, sql, *args):
        with self.runtime.core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all(sql, args)]

    def notices(self, kind) -> list[str]:
        return [r["text"] for r in self.q("SELECT text FROM notifications WHERE kind = ? ORDER BY created_at, rowid", kind)]

    def ask(self, text) -> str:
        return self.runtime.application_service._exemption_reply(self.runtime.wearer_user_id, text, self.w.clock.now())

    def press(self, kind, action, ident):
        return self.service.press_hygiene(self.runtime.wearer_user_id, ident, action, self.w.clock.now())

    def earn(self) -> None:
        """A token, and the secret moment is now."""
        now, before = self.w.clock.now(), len(self.releases())
        with self.runtime.core.transaction() as tx:
            insert_entry(tx, user_id=self.runtime.wearer_user_id, delta=1, entry_type=LedgerEntryType.EARN, reason_code="test", now=now)
        for _ in range(8):
            if self.q("SELECT 1 FROM release_plans WHERE status = 'planned'"):
                break
            if len(self.releases()) > before:                            # the secret moment is random and can come within these minutes
                return
            self.live(5 if self.frozen else 1)                           # the next reading of the lock shows the freeze
        with self.runtime.core.transaction() as tx:
            assert tx.execute("UPDATE release_plans SET target_at = ? WHERE status = 'planned'", (iso(self.w.clock.now()),)).rowcount == 1

    def tokens(self) -> int:
        with self.runtime.core.transaction() as tx:
            return balance(tx, self.runtime.wearer_user_id)

    def releases(self) -> list[str]:
        return [r["state"] for r in self.q("SELECT state FROM release_authorizations ORDER BY created_at, rowid")]


@pytest.fixture
def life(tmp_path):
    found = Life(tmp_path)
    found.to(EVENING)
    found.live(2)
    assert found.sent == [(LOCK, "freeze")]                              # the first sighting: the barrier goes up
    return found


class TestAnEarnedRelease:
    def test_it_opens_the_lock_for_two_hours_and_never_unfreezes_it(self, life) -> None:
        life.earn()
        life.live(3)
        assert life.door.hours == [2.0] and life.sent == [(LOCK, "freeze")] and life.frozen
        assert life.releases() == [ProviderState.PROVIDER_CONFIRMED.value] and life.tokens() == 0
        [text] = life.notices("release_opening")
        assert "released for 2 hours" in text and "hygiene opening" in text and "Relock in Chaster by " in text
        assert "you may come if you want" in text and "not one of your hygiene breaks" in text        # D244

    def test_relocked_in_time_it_ends_quietly_and_the_settings_go_back(self, life) -> None:
        life.earn()
        life.live(3)
        life.live(30)
        life.door.relock()
        life.live(100)
        [row] = life.q("SELECT * FROM wear_exemptions")
        assert row["status"] == "ended" and row["end_reason"] == "relocked_on_time" and row["decided_by"] == "release"
        assert life.door.config.extension("temporary-opening").config["openingTime"] == 900
        assert life.q("SELECT * FROM infraction_signals") == [] and life.sent == [(LOCK, "freeze")]

    def test_the_next_release_works_the_same_way_on_the_same_lock(self, life) -> None:
        for day in range(3):
            life.to(EVENING + timedelta(days=7 * day, minutes=5))
            life.live(11)
            life.earn()
            life.live(3)
            life.live(20)
            life.door.relock()
            life.live(110)
        assert life.door.hours == [2.0] * 3 and life.releases() == ["provider_confirmed"] * 3              # a token earned meanwhile just waits
        assert life.sent == [(LOCK, "freeze")] and len(life.notices("release_opening")) == 3

    def test_while_the_lock_is_open_already_the_release_waits_and_costs_nothing(self, life) -> None:
        card = life.ask("hygiene opening")
        ident = card.actions[0].action_id.split(":")[-1]
        life.press("hygiene", "hopen", ident)
        assert len(life.door.opens) == 1
        life.earn()
        life.live(5)
        assert life.tokens() == 1 and len(life.door.opens) == 1 and life.releases() == []
        life.door.relock()
        life.live(45)
        assert life.releases() == ["provider_confirmed"] and len(life.door.opens) == 2

    def test_a_second_token_the_same_day_waits_for_the_cooldown_instead_of_failing(self, life) -> None:
        life.earn()
        life.live(3)
        life.door.relock()
        life.live(125)                                                    # the first one is over
        life.earn()
        life.live(5)
        assert life.releases() == ["provider_confirmed"] and life.tokens() == 1 and len(life.door.opens) == 1

    def test_a_refusal_gives_the_token_back_and_the_keyholder_is_told(self, life) -> None:
        life.earn()
        life.door.open_status = 400
        life.live(3)
        assert life.releases() == ["provider_failed"] and life.tokens() == 1
        assert "token is back" in life.notices("release_opening")[0] and "couldn't open their lock" in life.told[0][1]
        life.door.open_status = 201
        life.q("SELECT 1")
        with life.runtime.core.transaction() as tx:
            tx.execute("UPDATE release_plans SET target_at = ? WHERE status = 'planned'", (iso(life.w.clock.now()),))
        life.live(3)
        assert life.releases()[-1] == "provider_confirmed" and life.tokens() == 0

    def test_an_unclear_answer_is_looked_up_never_sent_twice(self, life) -> None:
        life.earn()
        life.door.open_raises = OSError("reset")
        life.live(3)
        assert life.releases() == ["physical_state_unknown"] and life.tokens() == 0 and len(life.door.opens) == 1
        life.door.opened_at = iso(life.w.clock.now())                     # it did open after all
        life.live(3)
        assert life.releases() == ["provider_confirmed"] and len(life.door.opens) == 1

    def test_an_unclear_answer_that_never_opened_gives_the_token_back(self, life) -> None:
        life.earn()
        life.door.open_raises = OSError("reset")
        life.live(3)
        life.door.open_raises = None
        life.live(125)
        assert life.releases()[0] == "provider_failed" and life.door.config.extension("temporary-opening").config["openingTime"] in (900, 7200)
        assert not any("Welcome back" in t for t in life.notices("exemption_ended"))

    def test_relocking_late_is_asked_about_unless_their_switch_is_off(self, life) -> None:
        asked = []
        life.service.set_overrun_signal(lambda tx, row, relocked, now: asked.append(row["id"]) or True)
        life.earn()
        life.live(3)
        life.live(150)
        assert any("release time is over" in t for t in life.notices("exemption_overdue"))
        life.door.relock()
        life.live(2)
        assert len(asked) == 1
        life.runtime.features.set(life.runtime.wearer_user_id, "release_relock", False, life.w.clock.now())
        life.to(EVENING + timedelta(days=7))
        life.live(11)
        life.earn()
        life.live(3)
        assert life.door.hours[-1] == 24.0

    def test_a_halt_stops_it_and_the_token_stays(self, life) -> None:
        life.earn()
        ExecutionControl(life.runtime.db_path, core=life.runtime.core).set_halted(True, reason="wearer", now=life.w.clock.now())
        life.live(5)
        assert life.door.opens == [] and life.tokens() == 1


class TestCleaningAndExemptions:
    @pytest.mark.parametrize("words", ["can you unlock me to clean?", "I need a shower break", "hygiene opening", "Can I take my cage off to wash?"])
    def test_their_own_words_offer_the_hygiene_card_and_the_button_opens(self, life, words) -> None:
        card = life.ask(words)
        assert card is not None and any(a.action_id.startswith("exemption:hopen:") for a in card.actions)
        life.press("hygiene", "hopen", card.actions[0].action_id.split(":")[-1])
        assert len(life.door.opens) == 1 and life.door.opened_at is not None and life.sent == [(LOCK, "freeze")]

    def test_a_partner_and_a_reason_reach_their_cards_and_a_bare_plea_the_list(self, life) -> None:
        assert any("exemption:p" in a.action_id for a in life.ask("can you unlock me for my wife tonight").actions)
        assert life.ask("I need to take the cage off for a hospital scan").actions
        ways = life.ask("please unlock me").text
        assert "`hygiene opening`" in ways and "`wear exemption`" in ways and "`partner release`" in ways and "emergency unlock" in ways

    @pytest.mark.parametrize("words", ["when can I get out?", "don't unlock me yet", "can we go out for dinner", "I need to get out of bed", "I cleaned my cage today",
                                       "I can't wait to be let out", "can you open the door for me"])
    def test_ordinary_talk_goes_to_the_conversation(self, life, words) -> None:
        assert life.ask(words) is None

    def test_chaster_out_of_reach_is_tried_again_and_told(self, life) -> None:
        from chaster.extension_config import ConfigurationReport
        real, life.door.read = life.door.read, lambda **_: ConfigurationReport(configurations=[], problems=["down"])
        card = life.ask("hygiene opening")
        life.press("hygiene", "hopen", card.actions[0].action_id.split(":")[-1])
        assert "I keep trying" in life.notices("exemption_opening")[0] and life.door.opens == [] and life.told == []
        life.door.read = real
        life.live(1)
        assert len(life.door.opens) == 1 and any("open now" in t for t in life.notices("exemption_opening"))

    def test_the_ways_out_are_told_once_when_the_lock_is_connected(self, life) -> None:
        life.live(5)
        [text] = life.notices("ways_out")
        assert "hygiene opening" in text and "a week" in text


class TestANewLock:
    def test_without_a_lock_nothing_is_asked_and_a_new_one_is_picked_up(self, life) -> None:
        source, wiring = life.runtime.lock_source, life.runtime.wiring
        assert source.known_unlocked() is False and source.held_lock_id() == LOCK
        life.frozen = False
        life.show(LOCK, held=False)                                       # it ended (Chaster's emergency unlock, or their keyholder)
        source.refresh(life.w.clock.now())
        assert source.known_unlocked() is True and source.held_lock_id() is None and wiring.known_unlocked(life.w.clock.now())
        assert wiring.check_ins is None or wiring.check_ins._paused(life.w.clock.now())
        life.show(NEWER)
        life.reg.pair_lock(life.tenant_id, lock_id=NEWER, chaster_account_id=ACCOUNT, actor="system", now=life.w.clock.now())
        life.reg.confirm_pairing(life.tenant_id, actor="wearer_chaster_account", now=life.w.clock.now())
        life.live(12)
        assert source.known_unlocked() is False and life.sent == [(LOCK, "freeze"), (NEWER, "freeze")]
        life.door.config = _config()
        life.earn()
        life.live(3)
        assert life.door.hours == [2.0] and life.releases() == ["provider_confirmed"]

    def test_check_ins_begin_with_the_first_lock_and_their_time_zone(self, tmp_path) -> None:
        """D303, live 2026-12-26: check-ins (and three misses) before any lock was connected, at the owner's hours."""
        from system.wearer_locale import WearerLocaleStore
        e = E2E(tmp_path)
        now, checks, source = e.w.clock.now(), e.runtime.wiring.check_ins, e.runtime.lock_source
        WearerLocaleStore(e.runtime.core).set_timezone("Europe/Berlin", now=now)
        assert source.never_connected() and checks._is_paused(now)                        # a time zone alone is not enough
        e.reg.pair_lock(e.tenant_id, lock_id=LOCK, chaster_account_id=ACCOUNT, actor="system", now=now)
        assert checks._is_paused(now)                                                     # paired, not confirmed
        e.reg.confirm_pairing(e.tenant_id, actor="wearer_chaster_account", now=now)
        assert not source.never_connected() and not checks._is_paused(now)

    def test_an_unknown_time_zone_holds_the_check_ins_two_days_at_most(self, life) -> None:
        checks, now = life.runtime.wiring.check_ins, life.reg.get(life.tenant_id).pairing_confirmed_at
        with life.runtime.core.transaction() as tx:
            tx.execute("DELETE FROM wearer_locale")
        assert checks._is_paused(now) and checks._is_paused(now + timedelta(hours=47))
        assert not checks._is_paused(now + timedelta(hours=49))

    def test_disconnecting_the_lock_later_is_no_way_out_of_the_check_ins(self, life) -> None:
        life.live(1)
        life.runtime.lock_source.refresh(life.w.clock.now())
        life.runtime.lock_source._ready_tenant = lambda: None
        assert life.runtime.lock_source.never_connected() is False

    def test_never_read_is_not_unlocked(self, tmp_path) -> None:
        assert E2E(tmp_path).runtime.lock_source.known_unlocked() is False


def test_the_owner_is_wired_unchanged() -> None:
    from pathlib import Path
    bot = Path("bot/discord_bot.py").read_text(encoding="utf-8")
    assert "release_opener" not in bot and "notify_owner=_about_a_wearer," in bot and "bot.gateway.notify_owner = _about_a_wearer" in bot
    assert parse_iso("2026-10-17T14:00:00Z") == EVENING
