"""Prostate training, sensory deprivation, waiting at the door, temptations, the monthly review (owner, 2026-11-15/16; queue B4-B8)."""

from __future__ import annotations

import random
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from tests.lines.test_lines import core

U = "wearer"
NOW = datetime(2026, 11, 16, 17, 0, tzinfo=timezone.utc)


class TestCatalogue:
    def test_the_new_tasks_and_their_limits(self) -> None:
        from obedience.service import CATALOG, DEFAULT_OWNED, chaster_brief, suits
        by_key = {t.key: t for t in CATALOG}
        prostate = by_key["prostate_training"]
        assert prostate.modes == frozenset({"alone"}) and "never counted as a release" in prostate.dm_note
        assert chaster_brief(prostate.text) == "Prostate training: the vibrating plug in, lying down, hands off the cage. Photo of the plug base only."
        assert suits(by_key["sensory_kneel_eyes"], DEFAULT_OWNED, "alone") and "airpods" in DEFAULT_OWNED
        assert not suits(by_key["door_wait"], DEFAULT_OWNED, "alone")                 # needs the harness and a leash
        assert suits(by_key["door_wait"], DEFAULT_OWNED | {"bondage_harness", "leash"}, "alone")

    def test_sensory_deprivation_is_short_and_never_with_cuffs_behind(self) -> None:
        from obedience.service import ALL_GEAR, compose
        for seed in range(400):
            task = compose(random.Random(seed), set(), set(), ALL_GEAR, "alone", back_blind_ok=True)
            if task is not None and "+deaf" in task.key:
                assert "cuffs_back" not in task.key and "gag" not in task.key
                assert int(task.text.rsplit(" ", 2)[-2]) <= 15

    def test_the_leash_safety_note(self) -> None:
        from obedience.service import safety_notes
        assert "never the collar" in safety_notes("Kneeling at the door, the leash from your harness waist ring to the door handle.")


class TestTemptations:
    def _t(self, db, *, rolls, blocked=False, avg=Decimal("0.25")):
        from temptations.service import Ports, Temptations

        class Rng(random.Random):
            def __init__(self, values):
                super().__init__(1)
                self.values = list(values)

            def random(self):
                return self.values.pop(0) if self.values else 0.99

        return Temptations(db, user_id=U, rng=Rng(rolls), ports=Ports(
            today=lambda now: now.date(), free_time=lambda now: 16 <= now.hour < 22, blocked=lambda now: blocked,
            avg_daily=lambda: avg, local_clock=lambda t: t.strftime("%H:%M")))

    def _rows(self, db, sql):
        with db.transaction() as tx:
            return [dict(r) for r in tx.fetch_all(sql)]

    def test_offered_never_showing_the_cost_and_accepted(self, tmp_path) -> None:
        from temptations.service import get_temptation_costs
        db = core(tmp_path)
        t = self._t(db, rolls=[0.0, 0.9])                                       # offered today, not free
        t.tick(NOW)
        offer = self._rows(db, "SELECT * FROM temptation_offers")[0]
        at = datetime.fromisoformat(offer["offer_at"].replace("Z", "+00:00"))
        t.tick(at)
        note = self._rows(db, "SELECT text, actions_json FROM notifications WHERE kind = 'temptation'")[0]
        assert "no cumming" in note["text"] and "0.05" not in note["text"] and "about 5 hours" in note["text"] and "Accept" in note["actions_json"]
        assert "Accepted" in t.press(user_id=U, row_id=offer["id"], action="accept", now=at + timedelta(minutes=10))
        assert get_temptation_costs(db, U, (at - timedelta(days=1)).isoformat(), (at + timedelta(days=1)).isoformat()) == Decimal("0.05")

    def test_free_ones_say_so_and_expired_or_blocked_cost_nothing(self, tmp_path) -> None:
        db = core(tmp_path)
        t = self._t(db, rolls=[0.0, 0.1])                                       # offered today, free
        t.tick(NOW)
        offer = self._rows(db, "SELECT * FROM temptation_offers")[0]
        at = datetime.fromisoformat(offer["offer_at"].replace("Z", "+00:00"))
        t.tick(at)
        assert "This one is free." in self._rows(db, "SELECT text FROM notifications WHERE kind = 'temptation'")[0]["text"]
        t.tick(at + timedelta(hours=1, minutes=5))
        assert self._rows(db, "SELECT status FROM temptation_offers")[0]["status"] == "expired"
        assert t.press(user_id=U, row_id=offer["id"], action="accept", now=at + timedelta(hours=2)) == "That offer is gone."
        db2 = core(tmp_path / "b")
        t2 = self._t(db2, rolls=[0.0, 0.9], blocked=True)
        t2.tick(NOW)
        offer2 = self._rows(db2, "SELECT * FROM temptation_offers")[0]
        t2.tick(datetime.fromisoformat(offer2["offer_at"].replace("Z", "+00:00")))
        assert self._rows(db2, "SELECT status FROM temptation_offers")[0]["status"] == "skipped"

    def test_most_days_have_none(self, tmp_path) -> None:
        db = core(tmp_path)
        t = self._t(db, rolls=[0.5, 0.5])
        t.tick(NOW)
        t.tick(NOW + timedelta(hours=1))
        assert self._rows(db, "SELECT status FROM temptation_offers") == [{"status": "skipped"}]

    def test_delay_words(self) -> None:
        from temptations.service import delay_words
        assert delay_words(Decimal("0.05"), Decimal("0.05")) == "At your pace this would push your next token back by about a day."
        assert delay_words(Decimal("0.05"), None) == "It would push your next token back a little."


def test_the_pool_takes_the_cost_but_never_goes_below_zero() -> None:
    from release_engine.token_pool import apply_day
    assert apply_day(Decimal("0.02"), 0, 0, 0, earning=False, cost=Decimal("0.05")).pool_after == Decimal(0)
    assert apply_day(Decimal("0.50"), 0, 0, 0, earning=False, cost=Decimal("0.05")).pool_after == Decimal("0.45")


def test_the_monthly_review_on_the_first_sunday() -> None:
    from weekly_review.service import MONTHLY_ASK, WeekFacts, render_week
    facts = WeekFacts(start=date(2026, 11, 30), end=date(2026, 12, 7),
                      month={"name": "November", "days": 28, "tokens": 3, "check_ins_ok": 40, "check_ins_due": 50})
    text = render_week(facts)
    assert "Your month (November): 3 tokens earned, 40 of 50 check-ins" in text and MONTHLY_ASK in text



def test_an_accepted_temptation_can_have_the_bot_run_the_deep_diver(tmp_path) -> None:
    """Owner, 2026-11-28: "controlled by the system in every single task having it"; caged edging said plainly (2026-11-25)."""
    from datetime import timedelta
    from application.models import OutgoingMessage
    from temptations.service import OFFER

    class Toy:
        def __init__(self):
            self.started, self.stopped = [], 0

        def start(self, minutes, mode, *, profile, base, on_problem, on_done, on_started):
            self.started.append((minutes, profile))
            on_started()
            return True

        def stop(self):
            self.stopped += 1
            return True

    assert "caged edging" in OFFER and "hands only around the cage" in OFFER
    db = core(tmp_path)
    helper = TestTemptations()
    t = helper._t(db, rolls=[0.0, 0.9])
    t.tick(NOW)
    offer = helper._rows(db, "SELECT * FROM temptation_offers")[0]
    now = datetime.fromisoformat(offer["offer_at"].replace("Z", "+00:00"))
    t.tick(now)
    row_id = offer["id"]
    told = []
    t.toy, t.toy_level, t.notify = Toy(), lambda: 0.6, lambda key, text, actions: told.append(text)
    reply = t.press(user_id=U, row_id=row_id, action="accept", now=now)
    assert isinstance(reply, OutgoingMessage) and reply.actions[0].action_id == f"temptation:toy:{row_id}"
    run = t.press(user_id=U, row_id=row_id, action="toy", now=now + timedelta(minutes=2))
    assert isinstance(run, OutgoingMessage) and t.toy.started == [(15, "tease")] and told and "Don't cum" in told[0]
    assert t.press(user_id=U, row_id=row_id, action="toystop", now=now) == "Stopped."
    assert t.press(user_id="other", row_id=row_id, action="toy", now=now) == "That button isn't for you."



def test_edging_during_a_release_earns_a_little(tmp_path) -> None:
    """Owner, 2026-11-28: "Edging while released ... should add tokens instead of costing them" -> "+0.05, bot runs the toy"."""
    from datetime import timedelta
    from decimal import Decimal
    from application.models import OutgoingMessage
    from temptations.service import get_release_edge_rewards

    class Toy:
        def __init__(self):
            self.played, self.cb = 0.0, None

        def start(self, minutes, mode, *, profile, base, on_problem, on_done, on_started):
            self.cb = on_done
            on_started()
            return True

        def played_seconds(self):
            return self.played

    db = core(tmp_path)
    t = TestTemptations()._t(db, rolls=[0.99, 0.99])
    told = []
    t.toy, t.toy_level, t.notify = Toy(), lambda: 0.6, lambda key, text, actions: told.append((text, actions))
    t.last_release, t.release_session_over, t.clock_now = (lambda: ("auth-1", NOW)), (lambda at, now: False), (lambda: NOW)
    t.tick(NOW + timedelta(minutes=5))
    rows = TestTemptations()._rows(db, "SELECT * FROM release_edges")
    assert len(rows) == 1 and rows[0]["status"] == "offered"
    t.tick(NOW + timedelta(minutes=10))
    assert len(TestTemptations()._rows(db, "SELECT * FROM release_edges")) == 1          # once per release
    edge = rows[0]["id"]
    assert isinstance(t.press(user_id=U, row_id=edge, action="edge", now=NOW + timedelta(minutes=6)), OutgoingMessage)
    t.toy.played = 300.0
    t.toy.cb()                                                                             # stopped early: doesn't count
    assert "didn't run the full 15 minutes" in told[-1][0]
    assert t.press(user_id=U, row_id=edge, action="edgeyes", now=NOW) == "That session hasn't run its 15 minutes."
    t.press(user_id=U, row_id=edge, action="edge", now=NOW + timedelta(minutes=20))
    t.toy.played = 900.0
    t.toy.cb()
    assert told[-1][0].startswith("That's 15 minutes")
    assert "+0.05" in t.press(user_id=U, row_id=edge, action="edgeyes", now=NOW + timedelta(minutes=40))
    assert t.press(user_id=U, row_id=edge, action="edgeno", now=NOW + timedelta(minutes=41)) == "Already noted."
    assert get_release_edge_rewards(db, U, "2000-01-01", "2100-01-01") == Decimal("0.05")


def test_no_release_edging_without_a_fresh_release(tmp_path) -> None:
    from datetime import timedelta
    db = core(tmp_path)
    t = TestTemptations()._t(db, rolls=[0.99, 0.99])
    t.toy, t.notify = object(), lambda key, text, actions: None
    t.last_release, t.release_session_over = (lambda: ("auth-1", NOW)), (lambda at, now: False)
    t.tick(NOW + timedelta(hours=3))                                                       # too long after the release
    t.last_release = lambda: None
    t.tick(NOW)
    assert TestTemptations()._rows(db, "SELECT * FROM release_edges") == []


def test_his_offer_can_be_accepted_with_a_vibrator_on_the_cage(tmp_path) -> None:
    """D118 (owner, 2026-12-05): "Make temptations allow something like a vibrator on the cage to edge"."""
    import json
    from datetime import timedelta
    from application.models import OutgoingMessage
    from temptations.service import ACCEPT_CAGE_LABEL, ACCEPTED_CAGE, OFFER, get_temptation_costs

    class Toy:
        def __init__(self):
            self.started = []

        def start(self, minutes, mode, *, profile, base, on_problem, on_done, on_started):
            self.started.append(minutes)
            return True

    assert "vibrator on the cage" in OFFER and "hands only around the cage" in OFFER and "no cumming" in OFFER
    db = core(tmp_path)
    helper = TestTemptations()
    t = helper._t(db, rolls=[0.0, 0.9])
    t.tick(NOW)
    offer = helper._rows(db, "SELECT * FROM temptation_offers")[0]
    now = datetime.fromisoformat(offer["offer_at"].replace("Z", "+00:00"))
    t.tick(now)
    labels = [a["label"] for a in json.loads(helper._rows(db, "SELECT actions_json FROM notifications WHERE kind = 'temptation'")[0]["actions_json"])]
    assert labels == ["Accept: Deep Diver in", ACCEPT_CAGE_LABEL]
    assert t.press(user_id=U, row_id=offer["id"], action="acceptcage", now=now) == ACCEPTED_CAGE           # no toy: the plain text
    assert t.press(user_id=U, row_id=offer["id"], action="accept", now=now) == "That offer is gone."         # accepted once
    assert get_temptation_costs(db, U, (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()) == Decimal("0.05")
    events = helper._rows(db, "SELECT payload_json FROM domain_events WHERE event_type = 'temptations.accepted'")
    assert json.loads(events[0]["payload_json"])["way"] == "cage_vibrator"
    # With the toy: the Deep Diver on the cage can be run by the bot, the same 15 minutes.
    db2 = core(tmp_path / "b")
    t2 = helper._t(db2, rolls=[0.0, 0.9])
    t2.tick(NOW)
    offer2 = helper._rows(db2, "SELECT * FROM temptation_offers")[0]
    at = datetime.fromisoformat(offer2["offer_at"].replace("Z", "+00:00"))
    t2.tick(at)
    t2.toy, t2.toy_level, t2.notify = Toy(), lambda: 0.5, lambda key, text, actions: None
    reply = t2.press(user_id=U, row_id=offer2["id"], action="acceptcage", now=at)
    assert isinstance(reply, OutgoingMessage) and reply.actions[0].label == "It's on: run it" and "strap it against the cage" in reply.text
    assert isinstance(t2.press(user_id=U, row_id=offer2["id"], action="toy", now=at), OutgoingMessage) and t2.toy.started == [15]


def test_no_edging_offer_during_a_health_break(tmp_path) -> None:
    db = core(tmp_path)
    t = TestTemptations()._t(db, rolls=[0.99, 0.99])
    t.toy, t.last_release, t.release_session_over, resting = object(), (lambda: ("auth-1", NOW)), (lambda at, now: False), [True]
    t.resting = lambda now: resting[0]
    t.tick(NOW + timedelta(minutes=5))
    assert TestTemptations()._rows(db, "SELECT * FROM release_edges") == []
    resting[0] = False
    t.tick(NOW + timedelta(minutes=6))
    assert len(TestTemptations()._rows(db, "SELECT * FROM release_edges")) == 1
