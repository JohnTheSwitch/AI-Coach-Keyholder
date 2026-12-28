"""D312 (owner, 2026-12-28): a wearer who hasn't written for two days is left alone until they do. Invented wording, no network, no model."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from infrastructure.database import apply_transition
from infrastructure.time_format import iso
from silence.service import ASK, BACK
from system.tenant_factory import TenantRuntime
from tests.system.test_chaster_wearer_e2e import E2E
from tests.system.test_tenant_factory import NOW

HOUR = timedelta(hours=1)


@pytest.fixture
def rt(tmp_path):
    runtime = E2E(tmp_path).runtime
    with runtime.core.transaction() as tx:
        tx.execute("DELETE FROM conversation_messages")
    runtime.silence._unlocked = lambda now: False
    runtime.silence.not_yet = lambda now: False
    runtime.told = []
    runtime.silence._tell_owner = lambda key, text: runtime.told.append(text)
    return runtime


@pytest.fixture
def quiet(rt):
    rt.silence.heard(NOW)
    rt.silence.tick(NOW + 48 * HOUR)
    return rt


def notices(rt):
    with rt.core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'silence:%' ORDER BY rowid")]


def on(rt, at):
    return rt.silence.is_on(rt.wearer_user_id, at)


class TestStart:
    def test_two_days_and_one_kind_message(self, rt) -> None:
        rt.silence.heard(NOW)
        rt.silence.tick(NOW + 47 * HOUR)
        assert not on(rt, NOW + 47 * HOUR) and notices(rt) == []
        for h in (48, 49, 90):
            rt.silence.tick(NOW + h * HOUR)
        assert on(rt, NOW + 49 * HOUR) and notices(rt) == [ASK] and len(rt.told) == 1

    def test_never_without_a_lock(self, rt) -> None:
        rt.silence.heard(NOW)
        rt.silence._unlocked = lambda now: True
        rt.silence.tick(NOW + 90 * HOUR)
        assert not on(rt, NOW + 90 * HOUR)

    @pytest.mark.parametrize("off, silent", [(12, True), (30, False)])
    def test_a_day_without_the_bot_is_no_silence(self, rt, off, silent) -> None:
        from audit_log.service import record_downtime
        rt.silence.heard(NOW)
        record_downtime(rt.core, down_since=NOW + HOUR, back_at=NOW + (1 + off) * HOUR, deadlines_moved=0, now=NOW + 49 * HOUR)
        rt.silence.tick(NOW + 50 * HOUR)
        assert on(rt, NOW + 50 * HOUR) is silent

    def test_the_owner_never_has_one(self) -> None:
        assert "silence.service" not in (Path(__file__).parents[2] / "bot" / "discord_bot.py").read_text(encoding="utf-8")


class TestWhileItRuns:
    def test_everything_a_vacation_pauses_is_paused(self, quiet) -> None:
        at, wearer, vacation = NOW + 50 * HOUR, quiet.wearer_user_id, quiet.wiring.vacation
        assert vacation.is_paused(wearer, at) and not vacation.is_vacation(wearer, at)
        assert vacation.covers(wearer, NOW + 49 * HOUR, NOW + 60 * HOUR) and not vacation.covers(wearer, NOW, NOW + 60 * HOUR)
        assert quiet.wiring.check_ins._is_paused(at) and quiet.lines.resting(at)

    def test_no_release_opens(self, quiet) -> None:
        assert quiet.wiring.release_task.release_busy(NOW + 50 * HOUR)

    def test_routine_notices_stay_away(self, quiet) -> None:
        from notifications.queue import enqueue_in_transaction

        def put(kind):
            return apply_transition(quiet.core, write=lambda tx, _s: enqueue_in_transaction(
                tx, user_id=quiet.wearer_user_id, kind=kind, dedupe_key=f"x:{kind}", text="x", now=NOW + 50 * HOUR))
        assert not put("milestone") and put("settings")

    def test_a_question_waits_and_gets_its_time_back(self, quiet) -> None:
        from infractions.signals import SignalKind
        from infractions.excuses import Excuses
        from infractions.signals import InfractionSignals
        signals = InfractionSignals(core=quiet.core, excuses=Excuses(quiet.core), judge=None, register_incident=lambda s, n: None,
                                    confirm_incident=lambda *a, **k: None)
        signals.on_hold = lambda at: on(quiet, at)
        quiet.silence.on_end = lambda since, now: signals.give_time_back(since=since, now=now)
        signals.raise_signal(user_id=quiet.wearer_user_id, kind=SignalKind.OBEDIENCE_MISSED, subject_id="t1", trust_domain="routine", detail="d", wearer_text="w",
                             now=NOW + 47 * HOUR)
        assert signals.advance(NOW + 200 * HOUR, window_of=None) == 0 and signals.rows()[0]["status"] == "waiting"
        back = NOW + 201 * HOUR
        quiet.silence.heard(back)
        with quiet.core.transaction() as tx:
            row = tx.fetch_one("SELECT status, review_after FROM infraction_signals")
        assert row["status"] == "waiting" and row["review_after"][:19] >= iso(back + 24 * HOUR)[:19]

    def test_a_word_ends_it_kindly(self, quiet) -> None:
        back = NOW + 80 * HOUR
        quiet.silence.heard(back)
        quiet.silence.heard(back + HOUR)
        assert not on(quiet, back + HOUR) and notices(quiet) == [ASK, BACK] and len(quiet.told) == 2
        assert "Do not scold" in quiet.silence.tone(back + HOUR) and quiet.silence.tone(back + 3 * HOUR) is None

    def test_a_photo_ends_it_too(self, quiet) -> None:
        apply_transition(quiet.core, write=lambda tx, _s: tx.execute(
            "INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, submitted_at) VALUES "
            "('a', ?, '2026-01-01', 'k', 't', ?, 'passed', ?, ?)", (quiet.wearer_user_id, iso(NOW), iso(NOW), iso(NOW + 60 * HOUR))))
        quiet.silence.tick(NOW + 61 * HOUR)
        assert not on(quiet, NOW + 61 * HOUR)

    def test_their_own_message_ends_it(self, quiet) -> None:
        quiet.application_service = SimpleNamespace(handle_message=lambda m: "ok")
        quiet.clock = SimpleNamespace(now=lambda: NOW + 70 * HOUR)
        TenantRuntime.handle_message(quiet, SimpleNamespace(received_at=NOW + 70 * HOUR))
        assert not on(quiet, NOW + 71 * HOUR)

    def test_the_whole_wiring_with_tasks_and_questions(self, tmp_path) -> None:
        """The wearer's real obedience and detector parts read the same silence."""
        from system.tenant_factory import TenantFactory
        signals, task = SimpleNamespace(on_hold=None, give_time_back=lambda **k: 0), SimpleNamespace(user_id="u", release_busy=lambda now: False)
        core = E2E(tmp_path).runtime.core
        vacation = SimpleNamespace(silence=None)
        wiring = SimpleNamespace(check_ins=None, vacation=vacation, release_task=task, known_unlocked=lambda now: False)
        runtime = SimpleNamespace(wiring=wiring, wearer_user_id="u", detectors=SimpleNamespace(signals=signals), lines=SimpleNamespace(resting=None),
                                  tenant_id="t", silence=None)
        factory = SimpleNamespace(_shared=SimpleNamespace(notify_owner=None), _teller=None)
        TenantFactory._silence(factory, runtime, SimpleNamespace(), core, SimpleNamespace(local=lambda at: at))
        runtime.silence.heard(NOW)
        runtime.silence.tick(NOW + 48 * HOUR)
        at = NOW + 49 * HOUR
        assert signals.on_hold(at) and task.release_busy(at) and runtime.lines.resting(at) and vacation.silence is runtime.silence
        runtime.silence.heard(at)
        assert not signals.on_hold(at) and not task.release_busy(at)
