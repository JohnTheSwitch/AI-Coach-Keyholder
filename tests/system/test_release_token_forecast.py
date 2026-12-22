"""Owner, 2026-12-06 ("seeing the consequences of my actions does more than the uncertainty"; "Yes, build it"): after a day that pushed back the
token that pays for the release, one DM with the old and the new day. Never the pool, the count or a release hour."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from system.release_token_forecast import day_words, expected_day, moved_notice
from tests.system.test_daily_evaluation import MON, TUE, World, local

D = Decimal


class TestTheProjection:
    def test_counts_days_until_the_balance_pays_a_release(self) -> None:
        start = date(2026, 12, 6)
        assert expected_day(start, D("1.139"), -3, D("1.65"), D("0.32")) == date(2026, 12, 23)
        assert expected_day(start, D("1.5"), 0, D("1.65"), D("0.32")) == start          # today's evaluation pays it
        assert expected_day(start, D("0"), 1, D("1.65"), D("0.32")) is None             # already paid for
        assert expected_day(start, D("0"), 0, D("1.65"), D("0")) is None

    def test_the_text_names_days_only(self) -> None:
        text = moved_notice(date(2026, 12, 7), "a missed check-in", date(2026, 12, 23), date(2026, 12, 24))
        assert "Monday 7 Dec" in text and "Wednesday 23 Dec to Thursday 24 Dec" in text and "token" in text
        assert not any(w in text for w in ("pool", "0.", ":"))


def notices(w):
    with w.core.transaction() as tx:
        return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind = 'release_token_forecast'")]


def incident(w, at):
    from system.composition import _LOW_SEVERITY_EVIDENCE
    from trust_manager.models import ConfirmationSource, IncidentConfirmation
    inc = w.tm.register_incident_report(rule_group_id="x", trust_domain="routine", description="d", evidence=_LOW_SEVERITY_EVIDENCE, now=at)
    w.tm.confirm_incident(inc.id, new_confirmation=IncidentConfirmation.CONFIRMED, source=ConfirmationSource.SYSTEM_VERIFIED,
                          evidence_description="e", now=at)


class TestTheNotice:
    def test_a_day_with_an_incident_says_how_far_it_moved(self, tmp_path) -> None:
        w = World(tmp_path)
        w.task.release_forecast = True
        incident(w, local(MON, 12))
        w.task.run(local(TUE, 1))
        [text] = notices(w)
        assert "Monday 12 Oct cost you time (a confirmed incident" in text and "moved from" in text

    def test_a_clean_day_says_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        w.task.release_forecast = True
        w.task.run(local(TUE, 1))
        assert notices(w) == []

    def test_a_missed_check_in(self, tmp_path) -> None:
        w = World(tmp_path)
        w.task.release_forecast = True
        w.check_in(MON, 0, "answered")
        w.check_in(MON, 1, "missed")
        w.task.run(local(TUE, 1))
        [text] = notices(w)
        assert "(a missed check-in)" in text

    def test_off_unless_switched_on(self, tmp_path) -> None:
        w = World(tmp_path)
        incident(w, local(MON, 12))
        w.task.run(local(TUE, 1))
        assert notices(w) == []

    def test_his_install_only(self) -> None:
        from pathlib import Path
        text = (Path(__file__).parent.parent.parent / "system" / "composition.py").read_text(encoding="utf-8")
        assert "out.daily.release_forecast = is_his_install(wearer_id)" in text


class TestOnRequest:
    """D181 (owner, 2026-12-11: "Yes"): the same day whenever he asks when he'll be released."""

    def test_the_day_the_notice_would_name(self, tmp_path) -> None:
        w = World(tmp_path)
        assert w.task.get_expected_release_token_day() is None                                     # off: another wearer's bot never tells
        w.task.release_forecast = True
        assert w.task.get_expected_release_token_day() is None                                     # nothing evaluated yet
        incident(w, local(MON, 12))
        w.task.run(local(TUE, 1))
        day = w.task.get_expected_release_token_day()
        assert day >= TUE and f" to {day_words(day)}. Every clean day" in notices(w)[0]

    def test_never_once_a_token_is_there(self, tmp_path) -> None:
        from infrastructure.database import apply_transition
        from release_engine.ledger import LedgerEntryType, insert_entry
        w = World(tmp_path)
        w.task.release_forecast = True
        w.task.run(local(TUE, 1))
        assert w.task.get_expected_release_token_day() is not None
        apply_transition(w.core, write=lambda tx, _s: insert_entry(tx, user_id="wearer", delta=1, entry_type=LedgerEntryType.EARN, reason_code="test", now=local(TUE, 2)))
        assert w.task.get_expected_release_token_day() is None

    def test_only_his_bot_is_given_it(self) -> None:
        from pathlib import Path
        root = Path(__file__).parent.parent.parent
        assert "token_day=" in (root / "bot" / "discord_bot.py").read_text(encoding="utf-8")
        assert "token_day=" not in (root / "system" / "tenant_factory.py").read_text(encoding="utf-8")


def test_the_day_a_token_is_earned_is_no_setback(tmp_path) -> None:
    """D174: right after a token the pool starts again, and the wearer was told their release had moved beyond a year."""
    from system.release_token_forecast import notify_if_moved_in_transaction
    from infrastructure.database import apply_transition
    w = World(tmp_path)
    day = dict(user_id="wearer", day=MON, now=local(TUE, 1), pool_before=D("1.5"), pool_after=D("0.1"), balance_after=1, tokens_earned=1, threshold=D("1.65"), trust=D("0.5"),
               violations=0, check_ins_due=2, check_ins_ok=2, cost=D("0"))
    assert apply_transition(w.core, write=lambda tx, _s: notify_if_moved_in_transaction(tx, **day)) is False and notices(w) == []


def test_a_paused_day_never_moves_it(tmp_path) -> None:
    w = World(tmp_path)
    w.task.release_forecast = True
    w.task.plans_on = lambda day: True
    w.task.run(local(MON + timedelta(days=1), 1))
    assert notices(w) == []


class TestAMissedWorkoutCostsAnotherDay:
    """Owner, 2026-12-06 ("I will always eventually get released even if I missed all the workouts, but it will take significantly longer";
    chose "1 clean day"): an unexplained missed full workout also takes one clean day's progress off the pool."""

    @staticmethod
    def _missed(w, key, *, task_id="ob-1", at=None):
        from infrastructure.time_format import iso
        at = at or local(MON, 21)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, slot, anytime) "
                         "VALUES (?, ?, ?, ?, 'Workout done.', ?, 'failed', ?, 0, 0)", (task_id, "wearer", MON.isoformat(), key, iso(at), iso(at)))
            conn.execute("INSERT INTO infraction_signals (id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, "
                         "created_at, decided_at) VALUES (?, 'wearer', 'obedience_missed', ?, 'routine', 'd', 'confirmed', ?, 'inc-x', ?, ?)",
                         (f"s-{task_id}", task_id, iso(at), iso(at), iso(at)))
            conn.commit()

    def test_a_full_session_costs_one_clean_day(self, tmp_path) -> None:
        from release_engine.token_pool import daily_progress
        w = World(tmp_path)
        w.task.training_miss_cost = True
        self._missed(w, "training:legs_a")
        facts = w.task._facts(MON)
        assert facts.cost == daily_progress(0, 0, D(str(w.score())))           # no clean days yet: a plain clean day's progress

    def test_a_short_session_or_the_switch_off_costs_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        w.task.training_miss_cost = True
        self._missed(w, "training:short:upper_short")
        assert w.task._facts(MON).cost == 0
        w2 = World(tmp_path / "b")
        self._missed(w2, "training:legs_a")
        assert w2.task._facts(MON).cost == 0

    def test_his_install_only(self) -> None:
        from pathlib import Path
        text = (Path(__file__).parent.parent.parent / "system" / "composition.py").read_text(encoding="utf-8")
        assert "out.daily.training_miss_cost = out.daily.release_forecast" in text
