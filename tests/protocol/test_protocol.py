"""The protocol ladder, no debate, forms of address, the wellbeing check (owner, 2026-11-15/16; autonomous queue A2-A4). No network."""

from __future__ import annotations

import random
from datetime import datetime, time, timedelta, timezone

from protocol.program import EXAMS, TOP_STEP, Can, step_text
from protocol.service import (ASK_PROPERLY, CALM_CHECK, HOLD_DAYS, RULES_STAND, WINDOW_OVER, Ports, ProtocolLadder, get_protocol_state,
                              is_pushback)
from tests.lines.test_lines import core

U = "wearer"
MON = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)          # a Monday (UTC = local in these tests)


class World:
    def __init__(self, tmp_path) -> None:
        self.core = core(tmp_path)
        self.paused, self.lines, self.task_open, self.left, self.misses = False, 0, False, None, 0
        self.duties, self.tasks, self.can, self.held, self.training = [], [], Can(), None, False
        self.on, self.asks = True, None
        self.ladder = ProtocolLadder(self.core, user_id=U, ports=Ports(
            local=lambda t: t, to_utc=lambda d, t: datetime.combine(d, t, tzinfo=timezone.utc), quiet_end=time(7, 0), quiet_start=time(22, 0),
            paused=lambda now: self.paused, open_lines=lambda: self.lines, todays_task_open=lambda now: self.task_open,
            window_left_hours=lambda now: self.left, enabled=lambda: self.on, can=lambda: self.can, held_from=lambda now: self.held,
            open_duty=lambda slot, day, deadline, now: self.duties.append((slot, day)), duty_misses=lambda since: self.misses,
            plan_task=self._plan, tasks=lambda lo, hi: [r for r in self.tasks if lo.isoformat() <= r["local_date"] <= hi.isoformat()],
            set_text=self._set, slot=self._slot, training_open=lambda now: self.training,
            may_offer=lambda now: self.asks if self.asks is not None else False, switch=self._switch), rng=random.Random(1))

    def _switch(self, on, now):
        self.on = on

    def _slot(self, day, minutes, now):
        at = datetime.combine(day, time(20, 0), tzinfo=timezone.utc)
        return at if at > now else None

    def _plan(self, day, key, text, at, now):
        self.tasks.append({"id": f"t{len(self.tasks)}", "local_date": day.isoformat(), "key": key, "status": "planned", "outcome": None, "text": text})
        return self.tasks[-1]["id"]

    def _set(self, row_id, text):
        row = next(r for r in self.tasks if r["id"] == row_id)
        row["text"] = text
        return True

    def notes(self):
        with self.core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind = 'protocol' ORDER BY created_at, rowid")]

    def rung(self):
        return get_protocol_state(self.core, U)["rung"]

    def climb_to(self, rung, start=MON):
        """Straight to a step: its row as if every step before it had been held."""
        self.ladder.tick(start)
        with self.core.transaction() as tx:
            tx.execute("UPDATE protocol_ladder SET rung = ?, rung_since = ?, next_at = NULL", (rung, start.isoformat().replace("+00:00", "Z")))
        return start


class TestTheLadder:
    def test_starts_at_the_morning_report_and_climbs_after_two_weeks_announced_a_day_ahead(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        assert w.rung() == 1
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS - 1))
        assert w.notes() == []
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS))
        assert w.rung() == 1 and "Tomorrow step 2 of 25 starts" in w.notes()[-1] and step_text(2, Can()) in w.notes()[-1]
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS + 1, minutes=1))
        assert w.rung() == 2 and "from now on" in w.notes()[-1]

    def test_two_misses_hold_it_and_a_pause_too(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        w.misses = 2
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS))
        assert w.notes() == []
        w.misses, w.paused = 0, True
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS + 1))
        assert w.notes() == []
        w.paused = False
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS + 2))
        assert len(w.notes()) == 1

    def test_an_announced_rule_waits_for_the_end_of_a_break(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS))
        w.paused = True
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS + 2))
        assert w.rung() == 1
        w.paused = False
        w.ladder.tick(MON + timedelta(days=HOLD_DAYS + 3))
        assert w.rung() == 2


class TestTheGate:
    def test_pushback_gets_one_fixed_reply_naming_the_open_item(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        assert w.ladder.gate(U, "That's so unfair", MON) == RULES_STAND
        w.lines = 20
        assert w.ladder.gate(U, "why do I have to do this", MON) == "The rule stands: the 20 lines you owe. Arguing changes nothing."
        w.left = 30.2
        assert "Penalty Window, about 30 hours left" in w.ladder.gate(U, "to je blbost", MON)
        assert w.ladder.gate(U, "How was your day?", MON) is None
        assert is_pushback("I won't do it") and not is_pushback("I wonder") and not is_pushback("I won't be home tonight")

    def test_health_always_passes(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(4)
        assert w.ladder.gate(U, "It hurts, this is unfair, I need to unlock", MON + timedelta(days=60)) is None

    def test_asking_properly_from_rung_two(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        assert w.ladder.gate(U, "can I have a hygiene opening", MON) is None          # rung 1: not yet
        at = w.climb_to(2)
        assert w.ladder.gate(U, "can I have a hygiene opening", at) == ASK_PROPERLY
        assert w.ladder.gate(U, "Please, a hygiene opening, I need a shower", at) is None
        assert w.ladder.gate(U, "when is my next release?", at) is None                 # a question, not a request

    def test_a_hard_answer_after_the_sunday_review_gets_a_calm_check(self, tmp_path) -> None:
        w = World(tmp_path)
        w.ladder.tick(MON)
        sunday = datetime(2026, 11, 22, 20, 0, tzinfo=timezone.utc)
        assert w.ladder.gate(U, "Honestly I'm struggling a bit", sunday) == CALM_CHECK
        assert w.ladder.gate(U, "Honestly I'm struggling a bit", sunday + timedelta(days=2)) is None


def test_the_praise_comes_back_when_the_window_ends(tmp_path) -> None:
    w = World(tmp_path)
    w.ladder.tick(MON)
    w.left = 10.0
    w.ladder.tick(MON + timedelta(minutes=5))
    assert w.notes() == []
    w.left = None
    w.ladder.tick(MON + timedelta(hours=11))
    assert w.notes() == [WINDOW_OVER]


def test_the_address_fragment() -> None:
    from conversation_engine.context_providers.address_provider import AddressContextProvider
    from conversation_engine.prompt_builder import _render_address
    window = AddressContextProvider(window_active=lambda now: True, praise_earned=lambda u, now: True).provide_context(subject_key=U, now=MON)
    assert window.data["praise"] is False and "no title or pet name" in _render_address(window.data)
    earned = AddressContextProvider(window_active=lambda now: False, praise_earned=lambda u, now: True,
                                    title=lambda u: "Sir").provide_context(subject_key=U, now=MON)
    text = _render_address(earned.data)
    assert "'slave'" in text and "'good boy' is fine" in text and "'Sir'" in text


def test_a_missed_task_becomes_a_missed_check_in(tmp_path) -> None:
    """Supervision writes the row: a chat message never answers it, and it counts among the misses that hold the next step."""
    from supervision.checkins import get_duty_misses
    from tests.supervision.test_checkins import MON as SMON, Env, U as SU, local
    e = Env(tmp_path, score=0.9, fraction=0.0)
    now = local(SMON, 18)
    day = now.date().isoformat()
    assert e.svc.open_duty(95, day, now, now) is not None and e.svc.open_duty(95, day, now, now) is None
    assert e.svc.on_user_message(SU, "just chatting", now) is False
    e.svc.tick(now + timedelta(minutes=5))
    assert [r["status"] for r in e.rows() if r["slot_index"] == 95] == ["missed"]
    assert get_duty_misses(e.core, SU, (now - timedelta(days=1)).isoformat()) == 1


def test_the_wiring_builds(tmp_path) -> None:
    """Smoke test for system/protocol_wiring.py (the bot imports it at start)."""
    from types import SimpleNamespace
    from system.protocol_wiring import build_address_provider, build_protocol
    db = core(tmp_path)
    cfg = SimpleNamespace(local=lambda t: t, to_utc=lambda d, t: datetime.combine(d, t, tzinfo=timezone.utc), quiet_end=time(7, 0), quiet_start=time(22, 0))
    check_ins = SimpleNamespace(open_duty=lambda *a: None, photos_on=lambda: True)
    ladder = build_protocol(db, user_id=U, check_ins=check_ins, window_cfg=cfg, paused=lambda now: False, todays_task_open=lambda now: False)
    ladder.tick(MON)
    assert ladder.gate(U, "this is unfair", MON) == RULES_STAND
    assert build_address_provider(db).provide_context(subject_key=U, now=MON).data == {"window": False, "praise": False, "title": None}
