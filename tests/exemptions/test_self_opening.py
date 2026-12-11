"""D167 (owner, 2026-12-10): on the weekend another wearer opens the lock themselves in Chaster for their free partner release, because the bot only answers while its PC is on."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from chaster.extension_plan import plan_wearer_lock
from exemptions.self_opening import LEAST_WAIT, PREPARE, WEEKDAY_SETTINGS, own_opening, wanted_settings
from exemptions.service import set_partner_weekend
from infractions.hygiene import HygieneWatch
from tests.chaster_execution.test_wearer_lock import lock
from tests.exemptions.test_partner_release import MON_0000, NOW, SAT_0000, U, Opening, PipelineWorld, bal, rows, weekend_service
from tests.chaster_execution.test_extension_guard import Reader, World

T = datetime(2026, 11, 5, 12, 0, tzinfo=timezone.utc)
SAT = datetime(2026, 11, 7, 5, 0, tzinfo=timezone.utc)                    # Saturday 00:00 in New York


def ext(*, regularity=172800, next_at=None, created=T, opened=None, config=None):
    return SimpleNamespace(config=config or {"allowOnlyKeyholderToOpen": True, "openingTime": 900}, regularity=regularity, next_action_at=next_at.isoformat() if next_at else None, created_at=created.isoformat() if created else None, opened_at=opened)


class TestTheWaitingTime:
    def test_it_ends_at_saturday_midnight(self) -> None:
        wanted = wanted_settings(ext(next_at=T + timedelta(days=2)), now=SAT, opens_at=SAT, hours=3, last_opening=None)
        assert wanted["config"] == {"allowOnlyKeyholderToOpen": False, "openingTime": 10800}
        assert timedelta(0) <= T + timedelta(seconds=wanted["regularity"]) - SAT <= timedelta(seconds=2)

    def test_it_is_stable_once_set(self) -> None:
        first = wanted_settings(ext(next_at=T + timedelta(days=2)), now=SAT, opens_at=SAT, hours=3, last_opening=None)["regularity"]
        again = wanted_settings(ext(regularity=first, next_at=T + timedelta(seconds=first)), now=SAT, opens_at=SAT, hours=3, last_opening=None)
        assert again["regularity"] == first
        assert wanted_settings(ext(regularity=first, next_at=None), now=SAT, opens_at=SAT, hours=3, last_opening=None)["regularity"] == first       # the weekend itself: it is possible now

    def test_after_another_opening_it_counts_from_there(self) -> None:
        friday = SAT - timedelta(hours=10)
        assert wanted_settings(ext(next_at=None), now=SAT, opens_at=SAT, hours=3, last_opening=friday)["regularity"] == 36001
        assert wanted_settings(ext(next_at=None), now=SAT, opens_at=SAT, hours=3, last_opening=SAT + timedelta(hours=4))["regularity"] == LEAST_WAIT.total_seconds() + 1

    def test_before_and_after_the_weekend_only_the_bot_opens_it(self) -> None:
        def at(now, opens_at=SAT, **kw):
            return wanted_settings(ext(**kw), now=now, opens_at=opens_at, hours=3, last_opening=None)

        assert at(SAT - PREPARE - timedelta(minutes=1)) == WEEKDAY_SETTINGS and WEEKDAY_SETTINGS["config"]["allowOnlyKeyholderToOpen"] is True
        assert at(SAT - PREPARE)["config"]["allowOnlyKeyholderToOpen"] is False == at(SAT + timedelta(days=1))["config"]["allowOnlyKeyholderToOpen"]
        assert at(SAT + timedelta(hours=20), opens_at=SAT + timedelta(days=7)) == WEEKDAY_SETTINGS                       # used, or the weekend is over
        assert at(SAT + timedelta(days=2), opens_at=SAT + timedelta(days=7), opened="2026-11-09T04:00:00Z") is None      # still open: nothing is touched

    def test_it_stays_as_it_is_while_it_can_be_opened(self) -> None:
        ready = {"allowOnlyKeyholderToOpen": False, "openingTime": 10800}
        wanted = wanted_settings(ext(regularity=99999, next_at=None, config=ready), now=SAT + timedelta(hours=5), opens_at=SAT, hours=3, last_opening=SAT - timedelta(days=1))
        assert wanted == {"config": ready, "regularity": 99999}

    def test_their_own_opening_is_read_from_the_lock(self) -> None:
        """D174: they opened and relocked while the PC was off; only the new waiting time shows it."""
        at = SAT + timedelta(hours=9)
        used = ext(regularity=146400, next_at=at + timedelta(seconds=146400))
        assert own_opening(used, opens_at=SAT, last_opening=None) == at == own_opening(ext(opened=at.isoformat()), opens_at=SAT, last_opening=None)
        assert wanted_settings(used, now=SAT + timedelta(days=1), opens_at=SAT, hours=3, last_opening=None) is None         # nothing changes until it is recorded
        assert own_opening(used, opens_at=SAT, last_opening=at + timedelta(minutes=1)) is None                              # one the bot knows
        assert own_opening(used, opens_at=SAT + timedelta(days=7), last_opening=None) is None                               # before the weekend
        new_lock = ext(regularity=172800, created=at, next_at=at + timedelta(days=2))                                       # a lock started on the weekend
        assert own_opening(new_lock, opens_at=SAT, last_opening=None) is None and own_opening(ext(), opens_at=SAT, last_opening=None) is None

    def test_an_unknown_start_leaves_the_lock_alone(self) -> None:
        assert wanted_settings(ext(created=None), now=SAT, opens_at=SAT, hours=3, last_opening=None) is None


def test_the_plan_changes_only_the_opening_and_is_undone_without_the_switch() -> None:
    opening = {"config": {"allowOnlyKeyholderToOpen": False, "openingTime": 10800}, "regularity": 146467}
    base = replace(lock(), extensions=tuple(replace(e, config={**e.config, "allowOnlyKeyholderToOpen": True}) if e.slug == "temporary-opening" else e for e in lock().extensions))
    body = {e["slug"]: e for e in plan_wearer_lock(base, photos=True, opening=opening).body["extensions"]}
    assert body["temporary-opening"]["regularity"] == 146467 and body["temporary-opening"]["config"]["openingTime"] == 10800
    assert body["temporary-opening"]["config"]["allowOnlyKeyholderToOpen"] is False and body["temporary-opening"]["config"]["penaltyTime"] == 0
    plain = {e["slug"]: e for e in plan_wearer_lock(base, photos=True).body["extensions"]}
    assert plain["temporary-opening"]["config"]["allowOnlyKeyholderToOpen"] is True


def test_the_guard_sets_it_and_a_fresh_read_holds(tmp_path) -> None:
    opening = {"config": {"allowOnlyKeyholderToOpen": False, "openingTime": 10800}, "regularity": 99999}
    after = plan_wearer_lock(lock(), photos=True, opening=opening).body["extensions"]
    done = replace(lock(), extensions=tuple(replace(e, config=a["config"], regularity=a["regularity"]) for e, a in zip(lock().extensions, after)))
    w = World(tmp_path, Reader(lock(), done))
    w.guard._wearer_photos, w.guard._wearer_opening = (lambda: True), (lambda extension, at: opening)
    assert w.guard.run(NOW) == [] and len(w.transport.calls) == 1 and w.guard.holds(lock().lock_id, NOW)


class TestTheirOwnOpening:
    def world(self, tmp_path, on=True):
        w = PipelineWorld(tmp_path)
        set_partner_weekend(w.core, U, on, NOW)
        return w, weekend_service(w.core, Opening())

    def test_it_is_this_weekends_free_release(self, tmp_path) -> None:
        w, s = self.world(tmp_path)
        at = SAT_0000 + timedelta(hours=20)
        assert s.weekend_opens_at(U, NOW) == SAT_0000 == s.weekend_opens_at(U, at)
        assert s.adopt_self_opening(U, "lock", at, at + timedelta(minutes=10))
        [row] = rows(w.core, "SELECT status, decided_by, hours, kind, opened_at, opening_lock_id FROM wear_exemptions")
        assert (row["status"], row["decided_by"], row["hours"], row["kind"], row["opening_lock_id"]) == ("approved", "partner", 3, "exemption", "lock") and bal(w.core) == 0
        [note] = rows(w.core, "SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'exemption:self_opened:%'")
        assert "You opened your lock yourself on Saturday 20:00, as agreed." in note["text"] and "Relock in Chaster before 23:00." in note["text"] and "I'm back" in note["actions_json"]
        assert not s.adopt_self_opening(U, "lock", at, at + timedelta(hours=1)) and s.last_opening("lock") == at
        assert s.weekend_opens_at(U, MON_0000) == SAT_0000 + timedelta(days=7)
        assert s.weekend_opens_at(U, at + timedelta(hours=5)) == SAT_0000 + timedelta(days=7)                 # used: only the next weekend again

    def test_found_later_it_is_still_the_free_one(self, tmp_path) -> None:
        w, s = self.world(tmp_path)
        at = SAT_0000 + timedelta(hours=20)
        assert s.adopt_self_opening(U, "lock", at, at + timedelta(hours=8))
        [note] = rows(w.core, "SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'exemption:self_opened:%'")
        assert "Relock" not in note["text"] and note["actions_json"] is None

    @pytest.mark.parametrize("hours", [-1, 49])
    def test_another_day_is_not(self, tmp_path, hours) -> None:
        w, s = self.world(tmp_path)
        assert not s.adopt_self_opening(U, "lock", SAT_0000 + timedelta(hours=hours), MON_0000 + timedelta(hours=3)) and rows(w.core, "SELECT * FROM wear_exemptions") == []

    def test_nothing_without_the_switch(self, tmp_path) -> None:
        w, s = self.world(tmp_path, on=False)
        assert s.weekend_opens_at(U, NOW) is None and not s.adopt_self_opening(U, "lock", SAT_0000 + timedelta(hours=2), SAT_0000 + timedelta(hours=3))

    def test_the_hygiene_watch_asks_nothing_about_it(self, tmp_path) -> None:
        w, s = self.world(tmp_path)
        at, now = SAT_0000 + timedelta(hours=20), SAT_0000 + timedelta(hours=28)
        history = [{"type": "temporary_opening_opened", "createdAt": at.isoformat()}, {"type": "temporary_opening_locked", "createdAt": (at + timedelta(hours=2)).isoformat()},
                   {"type": "temporary_opening_opened", "createdAt": (SAT_0000 - timedelta(hours=12)).isoformat()}]
        watch = HygieneWatch(core=w.core, user_id=U, trust_domain="hygiene", signals=None, list_worn_locks=lambda _n: ((SimpleNamespace(lock_id="lock", status="locked", emergency_unlocked=False),), []),
                             read_opening=lambda _l, _n: {"openedAt": None}, get_trust_score=lambda: None, interval_seconds=300, read_history=lambda _l, _n: history)
        watch.agreed = lambda lock_id, opened, n: s.adopt_self_opening(U, lock_id, opened, n)
        assert watch.poll(now) == []
        asked = rows(w.core, "SELECT opened_at FROM hygiene_openings")
        assert len(asked) == 1 and asked[0]["opened_at"].startswith((SAT_0000 - timedelta(hours=12)).strftime("%Y-%m-%dT%H"))          # the one on a weekday, as before
        assert len(rows(w.core, "SELECT * FROM partner_free_releases")) == 1
        watch.agreed = lambda *a: 1 / 0
        assert watch.poll(now + timedelta(hours=2)) == []                                                                       # never an error of the watch
