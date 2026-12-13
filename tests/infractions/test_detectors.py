"""The two detectors and their shared path to an Incident. Each safeguard of the owner's request and of philosophy 2.12, 3.2, 3.8 and 3.9 is an assertion here. No network."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from chaster.managed_locks import LockRole, ManagedLock, parse_lock
from infractions.excuses import Excuses
from infractions.hygiene import ROLLING_WEEK, HygieneWatch, OpeningNotAvailable, parse_opened_at, policy_for
from infractions.lock_claims import LockClaimWatch
from infractions.judge import ExplanationJudge
from infractions.signals import APPEAL_WINDOW, EVIDENCE, GRACE, JUDGE_GIVE_UP, RULE_GROUPS, UNANSWERED_RULE_GROUP, InfractionSignals, SignalKind
from infractions.wiring import DetectorWiring, build_detectors
from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso
from lock_state.models import LockReportStatus
from lock_state.repository import LockStateAdministration
from penalty_engine.models import FreezeReason
from system.dm_actions import HygieneDm, InfractionDm
from system.penalty_policy import make_penalty_engine
from system.periodic import run_periodic_cycle
from infrastructure.clock import FrozenClock
from trust_manager.models import ConfirmationSource, IncidentConfirmation, SeverityTier
from trust_manager.repository import TrustManager
from trust_manager.severity import assess_severity

ROOT = Path(__file__).parent.parent.parent
NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)
USER = "8f295e28-d129-45cd-9a90-2017f5d63318"
LOCK = "6ae98ca410556a82f4b0d1aa"
DOMAIN = "hygiene"
HIGH_TRUST, LOW_TRUST = 0.9, 0.3             # 7 breaks a week of 30 minutes; 3 of 20


def _lock(status="locked", unlocked_at=None, emergency=None, lock_id=LOCK) -> ManagedLock:
    return ManagedLock(role=LockRole.WEARER, lock_id=lock_id, title="t", status=status, is_frozen=False, is_test_lock=False, wearer_chaster_id=None, wearer_username=None,
                       keyholder_chaster_id=None, keyholder_username=None, unlocked_at=unlocked_at, emergency_unlocked=emergency)


class Model:
    """The language model's port: scripted verdicts, every prompt kept. An exception or an unknown answer is "not judged yet"."""

    def __init__(self) -> None:
        self.replies, self.prompts = [], []

    def __call__(self, system, user):
        self.prompts.append((system, user))
        reply = self.replies.pop(0) if self.replies else RuntimeError("model down")
        if isinstance(reply, Exception):
            raise reply
        return reply


def verdict(word, reason="Because."):
    return '{"verdict": "%s", "reason": "%s"}' % (word, reason)


class World:
    def __init__(self, tmp_path, *, score=HIGH_TRUST) -> None:
        self.core = CoreDatabase(tmp_path / "d.db")
        with self.core.raw_connection() as conn:
            for path in sorted((ROOT / "database" / "migrations").glob("*.sql")):
                conn.executescript(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES (?, ?, ?)", (USER, iso(NOW), iso(NOW)))
            conn.execute("INSERT INTO user_channel_identities (id, user_account_id, channel, external_id, created_at) VALUES ('i1', ?, 'discord', '42', ?)", (USER, iso(NOW)))
            conn.commit()
        self.trust = TrustManager(self.core.db_path, core=self.core)
        self.trust.create_domain(domain_id=DOMAIN, display_name="H", description="d", created_via_consent_id="c", now=NOW - timedelta(days=30))
        self.excuses = Excuses(self.core)
        self.confirmed = []

        def register(signal, now):
            self.trust.register_incident_report(rule_group_id=signal.rule_group, trust_domain=signal.trust_domain, description=signal.detail,
                                                evidence=EVIDENCE[signal.kind], now=now, incident_id=signal.incident_id)

        def confirm(incident_id, evidence, now, admitted=False):
            self.trust.confirm_incident(incident_id, new_confirmation=IncidentConfirmation.CONFIRMED, source=ConfirmationSource.SYSTEM_VERIFIED,
                                        evidence_description=evidence, now=now)
            self.confirmed.append((incident_id, admitted))

        self.model = Model()
        self.signals = InfractionSignals(core=self.core, excuses=self.excuses, judge=ExplanationJudge(self.model), register_incident=register, confirm_incident=confirm)
        self.signals.set_wearer(USER)
        self.locks, self.problems, self.opening, self.read_error = (_lock(),), [], None, None
        self.score = score

        def read(_lock_id, _now):
            if self.read_error:
                raise self.read_error
            return {"openedAt": self.opening, "requiresVerificationPicture": False}

        worn = lambda _now: (self.locks, self.problems)  # noqa: E731
        self.hygiene = HygieneWatch(core=self.core, user_id=USER, trust_domain=DOMAIN, signals=self.signals, list_worn_locks=worn, read_opening=read,
                                    get_trust_score=lambda: self.score, interval_seconds=120)
        self.claims = LockClaimWatch(core=self.core, user_id=USER, owner_user_id=USER, trust_domain=DOMAIN, signals=self.signals, excuses=self.excuses, list_worn_locks=worn)
        self.wiring = DetectorWiring(signals=self.signals, hygiene=self.hygiene, lock_claims=self.claims)
        self.dm = InfractionDm(self.signals, resolve_user=lambda d: USER if d == "42" else None, now=lambda: self.at)
        self.hygiene_dm = HygieneDm(self.hygiene, resolve_user=lambda d: USER if d == "42" else None, now=lambda: self.at)
        self.at = NOW

    def q(self, sql, args=()):
        with self.core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all(sql, args)]

    def break_(self, start, minutes, answer="planned"):
        """One whole opening, followed poll by poll, answered with the wearer's own button."""
        self.opening = iso(start)
        self.hygiene.poll(start)
        ident = self.q("SELECT id FROM hygiene_openings ORDER BY opened_at DESC, rowid DESC LIMIT 1")[0]["id"]
        for tick in range(120, minutes * 60, 120):
            self.hygiene.poll(start + timedelta(seconds=tick))
        if answer:
            self.at = start + timedelta(minutes=1)
            self.hygiene_dm.press(discord_user_id="42", action=answer, ident=ident)
        self.opening = None
        self.hygiene.poll(start + timedelta(minutes=minutes))
        return ident

    def advance(self, at):
        self.wiring.run(at)

    def status(self):
        return [(r["kind"], r["status"]) for r in self.q("SELECT kind, status FROM infraction_signals ORDER BY created_at, rowid")]

    def report(self, status, at):
        LockStateAdministration(self.core.db_path, core=self.core).report_status(user_id=USER, status=status, reported_via_consent_id="c", now=at)

    def incidents(self):
        return self.q("SELECT * FROM incidents")

    def wearer_cards(self):
        return self.q("SELECT * FROM notifications WHERE kind = 'infraction_wearer'")


class TestPolicy:
    @pytest.mark.parametrize("score,week,minutes", [(0.0, 3, 20), (0.44, 3, 20), (0.45, 5, 30), (0.84, 6, 30), (0.85, 7, 30), (1.0, 7, 30)])
    def test_the_design_table(self, score, week, minutes) -> None:
        policy = policy_for(score)
        assert (policy.breaks_per_week, policy.session_minutes) == (week, minutes)

    def test_parsing_the_provider_answer(self) -> None:
        assert parse_opened_at({"openedAt": None}) is None
        assert parse_opened_at({"openedAt": "2026-11-04T10:00:00.000Z"}).startswith("2026-11-04T10:00:00")
        for bad in ({}, [], {"openedAt": 5}):
            with pytest.raises(ValueError):
                parse_opened_at(bad)

    def test_the_lock_fields_are_read_from_the_provider(self) -> None:
        lock = parse_lock({"_id": "a", "unlockedAt": "2026-11-04T10:00:00.000Z", "emergencyUnlocked": True}, LockRole.WEARER)
        assert lock.unlocked_at == "2026-11-04T10:00:00.000Z" and lock.emergency_unlocked is True


class TestDuration:
    def test_a_planned_break_within_the_limit_raises_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 35)                                                   # 30 minutes + the 10-minute grace
        assert w.status() == []

    def test_an_overrun_planned_break_raises_one_signal_and_asks_the_wearer(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 45)
        assert w.status() == [("hygiene_duration", "waiting")]
        assert w.incidents() == [] and len(w.wearer_cards()) == 1            # nothing is recorded yet

    def test_a_lower_trust_shortens_the_limit(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        w.break_(NOW, 35)
        assert w.status() == [("hygiene_duration", "waiting")]

    def test_a_break_nobody_followed_is_never_judged_on_length(self, tmp_path) -> None:
        """If the bot was away the close is unknown, and a guess never counts against the wearer."""
        w = World(tmp_path)
        w.opening = iso(NOW)
        w.hygiene.poll(NOW)
        w.at = NOW
        w.hygiene_dm.press(discord_user_id="42", action="planned", ident=w.q("SELECT id FROM hygiene_openings")[0]["id"])
        w.opening = None
        w.hygiene.poll(NOW + timedelta(hours=9))
        assert w.q("SELECT duration_known FROM hygiene_openings") == [{"duration_known": 0}] and w.status() == []

    def test_an_opening_is_judged_only_once(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 45)
        w.score = LOW_TRUST
        for hour in range(3):
            w.hygiene.poll(NOW + timedelta(hours=hour + 1))
        assert len(w.status()) == 1


class TestFrequency:
    def test_the_break_past_the_weekly_allowance_raises_a_signal(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        for day in range(3):
            w.break_(NOW + timedelta(days=day), 15)
        assert w.status() == []
        w.break_(NOW + timedelta(days=3), 15)
        assert w.status() == [("hygiene_frequency", "waiting")]

    def test_the_window_rolls(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        for day in (0, 1, 2):
            w.break_(NOW + timedelta(days=day), 15)
        w.break_(NOW + ROLLING_WEEK + timedelta(days=1), 15)
        assert w.status() == []


class TestMandatoryAccessIsOutsideAllOfThis:
    """The owner's constraint: Mandatory Health Access and Emergency Overrides MUST NEVER trigger an incident (philosophy 3.8, 3.9, section 6)."""

    def test_a_health_need_is_never_measured_however_long(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 400, answer="health")
        assert w.status() == [] and w.incidents() == []

    def test_a_health_need_is_never_counted_however_often(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        for hour in range(40):
            w.break_(NOW + timedelta(hours=hour * 2), 90, answer="health")
        assert w.status() == [] and w.incidents() == []

    def test_health_needs_do_not_use_up_the_allowance(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        for hour in range(10):
            w.break_(NOW + timedelta(hours=hour), 5, answer="health")
        for day in range(3):
            w.break_(NOW + timedelta(days=day + 1), 15)
        assert w.status() == []

    def test_an_unanswered_opening_counts_for_nothing(self, tmp_path) -> None:
        """Silence is not evidence (2.12), and it may be someone dealing with exactly what this access exists for."""
        w = World(tmp_path, score=LOW_TRUST)
        for day in range(6):
            w.break_(NOW + timedelta(days=day), 300, answer=None)
        assert w.status() == [] and w.incidents() == []

    def test_planned_can_become_health_but_not_the_reverse(self, tmp_path) -> None:
        w = World(tmp_path)
        ident = w.break_(NOW, 5, answer="health")
        assert w.hygiene_dm.press(discord_user_id="42", action="planned", ident=ident).text.startswith("Already noted")
        assert w.q("SELECT classification FROM hygiene_openings") == [{"classification": "health"}]
        other = w.break_(NOW + timedelta(hours=1), 5)
        w.hygiene_dm.press(discord_user_id="42", action="health", ident=other)
        assert {r["classification"] for r in w.q("SELECT classification FROM hygiene_openings")} == {"health"}

    def test_the_wearers_word_clears_a_signal_before_any_incident_exists(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 45)
        signal = w.q("SELECT id FROM infraction_signals")[0]["id"]
        w.at = NOW + timedelta(hours=1)
        assert "for this one" in w.dm.press(discord_user_id="42", action="health", ident=signal).text          # D146: which one, first
        assert "doesn't count" in w.dm.press(discord_user_id="42", action="hyes", ident=signal).text
        w.advance(NOW + GRACE * 2)
        assert w.status() == [("hygiene_duration", "cleared")] and w.incidents() == []

    def test_an_emergency_override_excuses_an_overlapping_break(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 45)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO penalty_windows (id, created_at, status, base_duration_hours, extensions_hours, accumulated_active_hours, max_target_hours) "
                         "VALUES ('p', ?, 'frozen', 24, 0, 0, 336)", (iso(NOW),))
            conn.execute("INSERT INTO freeze_periods (id, penalty_window_id, started_at, reason) VALUES ('f', 'p', ?, 'emergency_override')", (iso(NOW + timedelta(minutes=10)),))
            conn.commit()
        w.advance(NOW + GRACE + timedelta(hours=1))
        assert w.q("SELECT status, cleared_reason FROM infraction_signals") == [{"status": "cleared", "cleared_reason": "emergency_override"}]
        assert w.incidents() == []

    def test_an_approved_exemption_excuses_an_overlapping_break(self, tmp_path) -> None:
        w = World(tmp_path)
        w.break_(NOW, 45)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, category, hours, status, created_at, decided_at, expires_at) VALUES ('e', ?, 'family', 24, 'approved', ?, ?, ?)",
                         (USER, iso(NOW - timedelta(hours=1)), iso(NOW - timedelta(hours=1)), iso(NOW + timedelta(hours=23))))
            conn.commit()
        w.advance(NOW + GRACE + timedelta(hours=1))
        assert w.status() == [("hygiene_duration", "cleared")] and w.incidents() == []

    def test_a_doubt_about_an_excuse_never_counts_against_the_wearer(self, tmp_path) -> None:
        w = World(tmp_path)
        assert Excuses(w.core, on_vacation=lambda *_a: 1 / 0).reason(USER, NOW, NOW) == "unreadable"

    def test_an_emergency_unlocked_lock_is_not_followed(self, tmp_path) -> None:
        w = World(tmp_path)
        w.locks = (_lock(emergency=True),)
        w.opening = iso(NOW)
        w.hygiene.poll(NOW)
        assert w.q("SELECT * FROM hygiene_openings") == []

    def test_the_catalog_keeps_no_mandatory_or_emergency_entry(self) -> None:
        from penalty_engine.violations_catalog import CATALOG, get
        assert not any("MANDATORY" in v.code or "EMERGENCY" in v.code for v in CATALOG)
        assert get("HYGIENE_MISUSE").detectable and get("EPISTEMIC_MISREPRESENTATION").detectable


class TestOpeningsTheBotMadeItself:
    def test_it_does_not_ask_about_them(self, tmp_path) -> None:
        """The bot opened it for a reason it already knows, so a planned-or-health question would be wrong."""
        w = World(tmp_path)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, minutes, opening_lock_id, opened_at) VALUES ('e', ?, 'approved', ?, 'hygiene', 30, ?, ?)",
                         (USER, iso(NOW), LOCK, iso(NOW)))
            conn.commit()
        w.opening = iso(NOW)
        w.hygiene.poll(NOW)
        assert w.q("SELECT * FROM hygiene_openings") == [] and w.q("SELECT * FROM notifications WHERE kind = 'hygiene_opening'") == []

    def test_a_planned_break_does_not_excuse_other_findings(self, tmp_path) -> None:
        w = World(tmp_path)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, minutes, decided_at, expires_at) VALUES ('e', ?, 'approved', ?, 'hygiene', 30, ?, ?)",
                         (USER, iso(NOW), iso(NOW), iso(NOW + timedelta(minutes=30))))
            conn.commit()
        assert w.excuses.reason(USER, NOW, NOW + timedelta(minutes=5)) is None


class TestTheLockHistory:
    """Owner, 2026-11-24: openings in the lock history the watch never saw (the PC was off) are asked about, then judged as usual."""

    def world(self, tmp_path, history):
        w = World(tmp_path)
        w.hygiene._history = lambda _lock, _now: history
        return w

    def test_a_missed_opening_is_asked_about_and_judged_on_its_real_length(self, tmp_path) -> None:
        start = NOW - timedelta(hours=8)
        w = self.world(tmp_path, [{"type": "temporary_opening_locked_late", "createdAt": iso(start + timedelta(minutes=50))},
                                  {"type": "temporary_opening_opened", "createdAt": iso(start)},
                                  {"type": "tasks_task_completed", "createdAt": iso(start - timedelta(hours=1))}])
        w.hygiene.poll(NOW)
        rows = w.q("SELECT id, opened_at, closed_at, duration_known FROM hygiene_openings")
        assert [(r["opened_at"], r["closed_at"], r["duration_known"]) for r in rows] == [(iso(start), iso(start + timedelta(minutes=50)), 1)]
        card = w.q("SELECT text, actions_json FROM notifications WHERE kind = 'hygiene_opening'")[0]
        assert "While I was away" in card["text"] and f"hygiene:planned:{rows[0]['id']}" in card["actions_json"]
        w.at = NOW
        w.hygiene_dm.press(discord_user_id="42", action="planned", ident=rows[0]["id"])
        w.hygiene.poll(NOW + timedelta(minutes=31))
        assert w.status() == [("hygiene_duration", "waiting")]             # 50 minutes against 30 + 10

    def test_once_only_and_never_one_the_bot_saw_or_opened(self, tmp_path) -> None:
        bot_opened, seen = NOW - timedelta(hours=5), NOW - timedelta(hours=3)
        w = self.world(tmp_path, [{"type": "temporary_opening_opened", "createdAt": iso(bot_opened)},
                                  {"type": "temporary_opening_opened", "createdAt": iso(seen + timedelta(seconds=20))},
                                  {"type": "temporary_opening_opened", "createdAt": iso(NOW - timedelta(days=5))}])   # too old to dig up
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, minutes, opening_lock_id, opened_at) VALUES ('e', ?, 'ended', ?, 'hygiene', 30, ?, ?)",
                         (USER, iso(bot_opened), LOCK, iso(bot_opened + timedelta(seconds=3))))
            conn.execute("INSERT INTO hygiene_openings (id, user_id, lock_id, opened_at, last_seen_open_at, closed_at) VALUES ('h', ?, ?, ?, ?, ?)",
                         (USER, LOCK, iso(seen), iso(seen), iso(seen + timedelta(minutes=10))))
            conn.commit()
        w.hygiene.poll(NOW)
        w.hygiene.poll(NOW + timedelta(hours=1))
        assert [r["id"] for r in w.q("SELECT id FROM hygiene_openings")] == ["h"]
        assert w.q("SELECT * FROM notifications WHERE kind = 'hygiene_opening'") == []

    def test_an_unreadable_history_changes_nothing(self, tmp_path) -> None:
        w = World(tmp_path)

        def boom(_lock, _now):
            raise OSError("down")

        w.hygiene._history = boom
        assert any("history" in p for p in w.hygiene.poll(NOW)) and w.q("SELECT * FROM hygiene_openings") == []


class TestReads:
    def test_a_failed_read_never_closes_an_opening(self, tmp_path) -> None:
        w = World(tmp_path)
        w.opening = iso(NOW)
        w.hygiene.poll(NOW)
        w.read_error = OSError("network")
        assert w.hygiene.poll(NOW + timedelta(minutes=2))
        assert w.q("SELECT closed_at FROM hygiene_openings") == [{"closed_at": None}]

    def test_a_lock_without_the_extension_is_not_a_problem(self, tmp_path) -> None:
        w = World(tmp_path)
        w.read_error = OpeningNotAvailable()
        assert w.hygiene.poll(NOW) == []

    def test_a_new_opening_asks_once(self, tmp_path) -> None:
        w = World(tmp_path)
        w.opening = iso(NOW)
        w.hygiene.poll(NOW)
        w.hygiene.poll(NOW + timedelta(minutes=2))
        assert len(w.q("SELECT * FROM notifications WHERE kind = 'hygiene_opening'")) == 1

    def test_a_card_answers_only_its_own_user(self, tmp_path) -> None:
        w = World(tmp_path)
        ident = w.break_(NOW, 5, answer=None)
        assert w.hygiene_dm.press(discord_user_id="999", action="health", ident=ident).text == "This isn't yours to answer."


class TestTheSystemDecides:
    """Owner, 2026-11-10: there is no second person. The wearer is asked, the answer is judged, and the system confirms what stays unexplained."""

    def _signal(self, w, minutes=45):
        w.break_(NOW, minutes)
        return w.q("SELECT id, incident_id FROM infraction_signals")[0]

    def _answer(self, w, signal, text, at=NOW + timedelta(hours=1), action="explain"):
        w.at = at
        w.dm.press(discord_user_id="42", action=action, ident=signal["id"])
        return w.signals.capture(USER, text, at)

    def test_the_question_has_explain_and_health_and_no_keyholder(self, tmp_path) -> None:
        w = World(tmp_path)
        self._signal(w)
        card = w.wearer_cards()[0]
        assert "Explain" in card["actions_json"] and "health or safety" in card["actions_json"] and "keyholder" not in card["text"].lower()
        assert w.q("SELECT * FROM notifications WHERE kind = 'infraction_keyholder'") == []

    def test_an_accepted_explanation_clears_it(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("explained")]
        reply = self._answer(w, signal, "The app timer froze and I could not relock until it updated.")
        assert "doesn't count" in reply.text and w.status() == [("hygiene_duration", "cleared")]
        w.advance(NOW + GRACE * 3)
        assert w.incidents() == []

    def test_the_model_checks_against_the_facts(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("explained")]
        self._answer(w, signal, "It was quick.")
        system, user = w.model.prompts[0]
        assert "Do not simply believe it" in system and "45 minutes" in user and "<<<EXPLANATION\nIt was quick.\nEXPLANATION>>>" in user

    def test_health_is_decided_by_code_without_a_model(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        reply = self._answer(w, signal, "My skin got irritated and I had to wash it properly.")
        assert w.model.prompts == [] and "doesn't count" in reply.text and w.status() == [("hygiene_duration", "cleared")]

    def test_unclear_asks_once_more_and_still_unclear_never_counts(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("unclear"), verdict("unclear")]
        assert "a little more" in self._answer(w, signal, "Stuff happened.").text
        reply = w.signals.capture(USER, "Just stuff, really.", NOW + timedelta(hours=1, minutes=5))
        assert "can't be sure" in reply.text and w.status() == [("hygiene_duration", "cleared")]

    def test_an_excused_window_is_settled_by_code_before_any_model(self, tmp_path) -> None:
        """Live, 2026-11-25: a wear exemption opened the lock inside the finding's window; his answer waited 9 hours on a model that was down."""
        w = World(tmp_path)
        signal = self._signal(w)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_at, expires_at) VALUES ('x', ?, 'approved', ?, 'exemption', 24, ?, ?)",
                         (USER, iso(NOW), iso(NOW + timedelta(minutes=10)), iso(NOW + timedelta(hours=24))))
            conn.commit()
        reply = self._answer(w, signal, "I have a wear exemption")
        assert "without consequence" in reply.text and w.model.prompts == [] and w.status() == [("hygiene_duration", "cleared")]

    def test_not_explained_counts_after_the_appeal_time(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained")]
        reply = self._answer(w, signal, "I just felt like it.")
        assert "appeal" in reply.text.lower() and [a.label for a in reply.actions][0] == "Appeal" and w.status() == [("hygiene_duration", "decided")]
        w.advance(NOW + timedelta(hours=1) + APPEAL_WINDOW - timedelta(minutes=1))
        assert w.incidents() == []
        w.advance(NOW + timedelta(hours=1) + APPEAL_WINDOW + timedelta(minutes=1))
        incident = w.incidents()[0]
        assert incident["confirmation"] == "confirmed" and incident["rule_group_id"] == "HYGIENE_MISUSE" and w.status() == [("hygiene_duration", "confirmed")]

    def test_an_accepted_appeal_clears_it(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained"), verdict("explained")]
        self._answer(w, signal, "I just felt like it.")
        reply = self._answer(w, signal, "I forgot: the app showed the wrong time.", at=NOW + timedelta(hours=2), action="appeal")
        assert "doesn't count" in reply.text and w.status() == [("hygiene_duration", "cleared")]
        w.advance(NOW + GRACE * 3)
        assert w.incidents() == []

    def test_one_appeal_then_it_counts_at_once(self, tmp_path) -> None:
        # Owner, 2026-11-13: one appeal for any judge, and it must bring something new.
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained"), verdict("not_explained")]
        self._answer(w, signal, "I just felt like it.")
        out = self._answer(w, signal, "The shower drain was blocked and the plumber came late.", at=NOW + timedelta(hours=2), action="appeal")
        assert "doesn't change" in out.text and w.incidents()[0]["confirmation"] == "confirmed"
        assert w.dm.press(discord_user_id="42", action="appeal", ident=signal["id"]).text.startswith("You can appeal only before it counts")
        assert "Do not simply believe it" in w.model.prompts[1][0] and "APPEAL" in w.model.prompts[1][1]

    def test_an_appeal_with_nothing_new_is_rejected_without_asking_the_model(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained"), verdict("explained")]
        self._answer(w, signal, "I just felt like it.")
        out = self._answer(w, signal, "Really, I just felt like it, sorry.", at=NOW + timedelta(hours=1, minutes=30), action="appeal")
        assert "anything new" in out.text and w.incidents()[0]["confirmation"] == "confirmed" and len(w.model.prompts) == 1

    def test_silence_about_a_hygiene_break_never_counts(self, tmp_path) -> None:
        """An unanswered break may be exactly the health need Mandatory Access exists for (3.9)."""
        w = World(tmp_path)
        self._signal(w)
        w.advance(NOW + GRACE + timedelta(hours=1))
        w.advance(NOW + GRACE * 3)
        assert w.status() == [("hygiene_duration", "cleared")] and w.incidents() == []

    def test_a_model_that_is_down_is_never_a_verdict(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        assert "shortly" in self._answer(w, signal, "The app crashed.").text
        assert w.status() == [("hygiene_duration", "judging")]
        w.advance(NOW + GRACE * 2)                                   # still down, and the deadline does not apply to an answer
        assert w.status() == [("hygiene_duration", "judging")]
        w.model.replies = [verdict("explained")]
        w.advance(NOW + GRACE * 2 + timedelta(minutes=5))
        assert w.status() == [("hygiene_duration", "cleared")]

    def test_an_answer_never_judged_goes_to_claude(self, tmp_path) -> None:
        """Owner, 2026-11-30 ("Goes to Claude's review"): no longer dropped; stopping the model is no way out."""
        w = World(tmp_path)
        signal = self._signal(w)
        self._answer(w, signal, "The app crashed.")
        w.advance(NOW + timedelta(hours=1) + JUDGE_GIVE_UP + timedelta(minutes=1))
        assert w.status() == [("hygiene_duration", "waiting")] and w.incidents() == []
        assert w.q("SELECT claude_review FROM infraction_signals")[0]["claude_review"] == "unjudged"

    def test_an_ordinary_message_is_not_an_answer(self, tmp_path) -> None:
        w = World(tmp_path)
        self._signal(w)
        assert w.signals.capture(USER, "Good morning!", NOW + timedelta(hours=1)) is None

    def test_an_answer_is_only_taken_soon_after_explain(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.at = NOW + timedelta(hours=1)
        w.dm.press(discord_user_id="42", action="explain", ident=signal["id"])
        assert w.signals.capture(USER, "Late answer.", NOW + timedelta(hours=3)) is None

    def test_only_the_wearer_can_answer(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        assert w.dm.press(discord_user_id="99", action="explain", ident=signal["id"]).text == "This isn't yours to answer."
        assert w.signals.press(user_id="someone", signal_id=signal["id"], action="health", now=NOW).text == "This isn't yours to answer."

    def test_the_old_buttons_decide_nothing(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        assert "Nobody decides this by button" in w.dm.press(discord_user_id="42", action="confirm", ident=signal["id"]).text
        assert w.status() == [("hygiene_duration", "waiting")]

    def test_health_still_ends_it_after_a_verdict(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained")]
        self._answer(w, signal, "No reason.")
        assert "for this one" in w.dm.press(discord_user_id="42", action="health", ident=signal["id"]).text
        assert "doesn't count" in w.dm.press(discord_user_id="42", action="hyes", ident=signal["id"]).text
        w.advance(NOW + GRACE * 3)
        assert w.incidents() == []

    def test_a_confirmed_first_overrun_is_a_warning_and_never_a_window(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained")]
        self._answer(w, signal, "No reason.")
        at = NOW + GRACE
        w.advance(at)
        assert run_periodic_cycle(w.core, "p", FrozenClock(at), rules_engine=None, executor=None)
        assert len(w.q("SELECT * FROM incident_warnings")) == 1 and w.q("SELECT * FROM penalty_windows") == []

    def test_a_confirmed_second_overrun_reaches_the_penalty_engine(self, tmp_path) -> None:
        w = World(tmp_path)
        first = self._signal(w)
        w.model.replies = [verdict("not_explained"), verdict("not_explained")]
        self._answer(w, first, "No reason.")
        at = NOW + GRACE
        w.advance(at)
        assert run_periodic_cycle(w.core, "p", FrozenClock(at), rules_engine=None, executor=None)
        w.break_(at + timedelta(days=1), 45)
        second = w.q("SELECT id FROM infraction_signals WHERE status = 'waiting'")[0]
        later = at + timedelta(days=1, hours=2)
        self._answer(w, second, "No reason again.", at=later)
        w.advance(later + APPEAL_WINDOW + timedelta(minutes=1))
        assert run_periodic_cycle(w.core, "q", FrozenClock(later + APPEAL_WINDOW + timedelta(minutes=2)), rules_engine=None, executor=None)
        assert len(w.q("SELECT * FROM penalty_windows")) == 1

    def test_a_retry_after_a_crash_does_not_duplicate_the_incident(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained")]
        self._answer(w, signal, "No reason.")
        w.trust.register_incident_report(rule_group_id="HYGIENE_MISUSE", trust_domain=DOMAIN, description="d", evidence=EVIDENCE[SignalKind.HYGIENE_DURATION],
                                         now=NOW, incident_id=signal["incident_id"])
        w.advance(NOW + GRACE)
        assert len(w.incidents()) == 1 and w.status() == [("hygiene_duration", "confirmed")]

    def test_proportionate_severity(self) -> None:
        assert assess_severity(EVIDENCE[SignalKind.HYGIENE_DURATION]) is SeverityTier.MINOR
        assert assess_severity(EVIDENCE[SignalKind.HYGIENE_FREQUENCY]) is SeverityTier.MINOR
        assert assess_severity(EVIDENCE[SignalKind.LOCK_CLAIM]) is SeverityTier.MAJOR

    def test_forget_all_erases_the_words_and_keeps_the_decision(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = self._signal(w)
        w.model.replies = [verdict("not_explained")]
        self._answer(w, signal, "My private words.")
        assert w.signals.forget_words(USER) == 1
        row = w.q("SELECT explanation, status, verdict FROM infraction_signals")[0]
        assert row == {"explanation": None, "status": "decided", "verdict": "not_explained"}


class TestAnAdmissionIsNotAReason:
    """Live 2026-11-10: "I take responsibility, I wasn't answering and I apologise" was accepted as a plausible reason, three times, once as an appeal."""

    def test_owning_up_counts_but_softened(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = TestTheSystemDecides()._signal(w)
        w.model.replies = ['{"verdict": "not_explained", "admitted": true, "reason": "An apology, not a reason."}']
        reply = TestTheSystemDecides()._answer(w, signal, "I take responsibility and I apologise.")
        assert "sorry isn't a reason" in reply.text and w.status() == [("hygiene_duration", "decided")]
        w.advance(NOW + GRACE)
        assert w.confirmed == [(signal["incident_id"], True)]

    def test_a_model_that_admits_and_excuses_at_once_is_read_as_not_explained(self) -> None:
        from infractions.judge import Verdict, parse_judgement
        assert parse_judgement('{"verdict": "explained", "admitted": true, "reason": "r"}').verdict is Verdict.NOT_EXPLAINED

    def test_the_judge_is_told(self) -> None:
        from infractions.judge import _SYSTEM
        assert "An apology, an admission" in _SYSTEM and "is NOT an explanation" in _SYSTEM

    def test_already_explained_is_judged_on_what_it_points_to(self, tmp_path) -> None:
        w = World(tmp_path)
        first = TestTheSystemDecides()._signal(w)
        w.model.replies = [verdict("explained")]
        TestTheSystemDecides()._answer(w, first, "The app timer froze.")
        w.break_(NOW + timedelta(days=1), 45)
        second = w.q("SELECT id FROM infraction_signals WHERE status = 'waiting'")[0]
        w.model.replies = [verdict("explained")]
        TestTheSystemDecides()._answer(w, second, "Already explained this one", at=NOW + timedelta(days=1, hours=2))
        assert "The app timer froze." in w.model.prompts[-1][1]

    def test_an_appeal_is_told_that_repeating_is_not_new(self) -> None:
        seen = []
        ExplanationJudge(lambda s, u: seen.append(u) or verdict("not_explained")).judge(detail="d", facts="f", explanation="the app crashed", appeal=True)
        assert "Repeating an answer, insisting, apologising or owning up is not new information." in seen[0]


class TestSilenceElsewhere:
    def test_an_unanswered_lock_claim_counts_but_only_as_a_warning(self, tmp_path) -> None:
        w = World(tmp_path)
        TestLockClaims()._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        TestLockClaims()._claim(w)
        deadline = NOW + timedelta(hours=1) + GRACE + timedelta(minutes=5)
        w.advance(deadline)
        assert w.status() == [("lock_claim", "decided")] and "Appeal" in w.wearer_cards()[-1]["actions_json"]
        w.advance(deadline + APPEAL_WINDOW + timedelta(minutes=1))
        incident = w.incidents()[0]
        assert incident["confirmation"] == "confirmed" and incident["rule_group_id"] == UNANSWERED_RULE_GROUP
        assert run_periodic_cycle(w.core, "p", FrozenClock(deadline + APPEAL_WINDOW * 2), rules_engine=None, executor=None)
        assert w.q("SELECT * FROM penalty_windows") == [] and len(w.q("SELECT * FROM incident_warnings")) == 1

    def test_an_escalation_incident_is_asked_about_instead_of_waiting_forever(self, tmp_path) -> None:
        w = World(tmp_path)
        w.trust.create_domain(domain_id="routine", display_name="R", description="d", created_via_consent_id="c", now=NOW - timedelta(days=30))
        incident = w.trust.register_incident_report(rule_group_id="CHECKIN_REPEATED_NONCOMPLIANCE", trust_domain="routine", description="three missed",
                                                    evidence=EVIDENCE[SignalKind.CHECKIN_NONCOMPLIANCE], now=NOW)
        w.advance(NOW + timedelta(minutes=1))
        assert w.status() == [("checkin_noncompliance", "waiting")] and len(w.wearer_cards()) == 1
        assert w.wearer_cards()[0]["text"].startswith("Wednesday 4 November:")          # three of these came at once: each says which day it is
        w.advance(NOW + timedelta(minutes=2))
        assert len(w.status()) == 1
        w.advance(NOW + GRACE + timedelta(minutes=5))
        w.advance(NOW + GRACE + APPEAL_WINDOW + timedelta(minutes=10))
        row = w.q("SELECT id, confirmation, rule_group_id FROM incidents")[0]
        assert row == {"id": incident.id, "confirmation": "confirmed", "rule_group_id": "CHECKIN_REPEATED_NONCOMPLIANCE"}

    def test_the_warning_only_group_is_pinned(self) -> None:
        from penalty_engine.repository import WARNING_ONLY_RULE_GROUPS
        assert UNANSWERED_RULE_GROUP in WARNING_ONLY_RULE_GROUPS and "CHECKIN_REPEATED_NONCOMPLIANCE" in WARNING_ONLY_RULE_GROUPS


class TestNoTrustInAnyText:
    def test_no_notice_carries_a_trust_value_or_the_limits(self, tmp_path) -> None:
        w = World(tmp_path, score=LOW_TRUST)
        for day in range(4):
            w.break_(NOW + timedelta(days=day), 40)
        w.advance(NOW + timedelta(days=5))
        texts = [r["text"] for r in w.q("SELECT text FROM notifications")] + [r["detail"] for r in w.q("SELECT detail FROM infraction_signals")]
        assert len(texts) > 4
        for text in texts:
            lowered = text.lower()
            assert "trust" not in lowered and "score" not in lowered and "level" not in lowered and not any(c.isdigit() for c in text)


UNLOCKED_LONG_AGO = "2026-11-01T10:00:00.000Z"


class TestLockClaims:
    def _armed(self, w):
        """A first pass with an older report: the baseline."""
        w.report(LockReportStatus.LOCKED_USER_REPORTED, NOW - timedelta(days=30))
        w.claims.poll(NOW)
        assert w.q("SELECT outcome FROM lock_claim_checks") == [{"outcome": "baseline"}]

    def _claim(self, w, status=LockReportStatus.LOCKED_USER_REPORTED, at=NOW + timedelta(hours=1)):
        w.report(status, at)
        problems = w.claims.poll(at + timedelta(minutes=2))
        rows = w.q("SELECT outcome FROM lock_claim_checks ORDER BY checked_at DESC, rowid DESC LIMIT 1")
        return (rows[0]["outcome"] if rows else None), problems

    def test_a_report_after_the_lock_ended_is_contradicted(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        assert self._claim(w)[0] == "contradicted"
        assert w.status() == [("lock_claim", "waiting")] and w.incidents() == []

    def test_the_first_report_after_arming_is_judged(self, tmp_path) -> None:
        """With no earlier report the first pass has nothing to baseline, and the next report must not slip through."""
        w = World(tmp_path)
        w.claims.poll(NOW)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        assert self._claim(w)[0] == "contradicted"

    def test_a_report_that_was_true_when_made_is_never_a_lie(self, tmp_path) -> None:
        """The whole point: the lock ended AFTER the report, so the report simply aged."""
        w = World(tmp_path)
        self._armed(w)
        report_at = NOW + timedelta(hours=1)
        w.locks = (_lock("unlocked", (report_at + timedelta(hours=2)).isoformat()),)
        assert self._claim(w, at=report_at)[0] == "stale" and w.status() == []

    def test_a_race_between_two_clocks_is_not_a_lie(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        report_at = NOW + timedelta(hours=1)
        w.locks = (_lock("unlocked", (report_at - timedelta(minutes=4)).isoformat()),)
        assert self._claim(w, at=report_at)[0] == "stale"

    def test_any_worn_lock_still_locked_makes_the_report_true(self, tmp_path) -> None:
        """The owner's account really does wear an unlocked lock beside a locked one."""
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO, lock_id="a"), _lock("locked", lock_id="b"))
        assert self._claim(w)[0] == "consistent"

    @pytest.mark.parametrize("locks", [(), (_lock("unlocked", None),), (_lock("deserted", UNLOCKED_LONG_AGO),), (_lock("unlocked", "garbage"),)])
    def test_uncertainty_is_left_alone(self, tmp_path, locks) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = locks
        assert self._claim(w)[0] == "stale" and w.status() == []

    def test_a_failed_read_judges_nothing_and_tries_again(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks, w.problems = (), ["wearer: api_error:500"]
        at = NOW + timedelta(hours=1)
        w.report(LockReportStatus.LOCKED_USER_REPORTED, at)
        assert w.claims.poll(at + timedelta(minutes=2)) == ["wearer: api_error:500"]
        assert len(w.q("SELECT * FROM lock_claim_checks")) == 1
        w.locks, w.problems = (_lock(),), []
        assert w.claims.poll(at + timedelta(minutes=4)) == [] and len(w.q("SELECT * FROM lock_claim_checks")) == 2

    def test_an_emergency_unlock_excuses_the_report(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO, emergency=True),)
        assert self._claim(w)[0] == "excused" and w.status() == []

    def test_an_exemption_excuses_the_report(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, category, hours, status, created_at, decided_at, expires_at) VALUES ('e', ?, 'family', 24, 'approved', ?, ?, ?)",
                         (USER, iso(NOW), iso(NOW), iso(NOW + timedelta(days=1))))
            conn.commit()
        assert self._claim(w)[0] == "excused" and w.status() == []

    def test_reporting_unlocked_while_chaster_says_locked_is_only_a_note(self, tmp_path) -> None:
        """Someone may be telling the truth about something their provider cannot see. Honesty never costs anything."""
        w = World(tmp_path)
        self._armed(w)
        assert self._claim(w, LockReportStatus.UNLOCKED_USER_REPORTED)[0] == "unlocked_while_locked"
        assert w.status() == [] and w.incidents() == []
        assert len(w.q("SELECT * FROM notifications WHERE kind = 'lock_claim_note'")) == 1

    def test_a_contradiction_is_asked_about_with_the_facts(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        self._claim(w)
        row = w.q("SELECT status, facts FROM infraction_signals")[0]
        assert row["status"] == "waiting" and "Reported 'locked'" in row["facts"] and "ended at" in row["facts"]

    def test_a_report_is_checked_once(self, tmp_path) -> None:
        w = World(tmp_path)
        self._armed(w)
        w.locks = (_lock("unlocked", UNLOCKED_LONG_AGO),)
        self._claim(w)
        w.claims.poll(NOW + timedelta(days=1))
        assert len(w.status()) == 1


class Config:
    db_path = None
    owner_user_id = USER
    chaster_execution_keyholder_user_id = USER
    enable_hygiene_watch = True
    enable_lock_claim_watch = True
    hygiene_trust_domain = "missing"
    lock_claim_trust_domain = "routine"
    detector_poll_seconds = 120


class Tokens:
    def call_with_token(self, *_a, **_k):
        raise AssertionError("wiring must not call Chaster")


class TestWiring:
    def test_off_by_default(self, tmp_path) -> None:
        w = World(tmp_path)
        config = Config()
        config.db_path, config.enable_hygiene_watch, config.enable_lock_claim_watch = w.core.db_path, False, False
        out = build_detectors(config, w.core, token_manager=Tokens(), lock_client=object(), connections=object())
        assert not out.active and out.notes == []

    def test_a_missing_domain_is_never_created_or_substituted(self, tmp_path) -> None:
        """3.7: the runtime never creates a Trust domain, and a hygiene finding stays in its own area."""
        w = World(tmp_path)
        config = Config()
        config.db_path = w.core.db_path
        out = build_detectors(config, w.core, token_manager=Tokens(), lock_client=object(), connections=object())
        assert out.hygiene is None and any("NOT active" in n and "missing" in n for n in out.notes)
        assert w.trust.get_domain_state("missing") is None

    def test_a_failing_watch_does_not_silence_the_other(self, tmp_path) -> None:
        w = World(tmp_path)

        class Boom:
            def poll(self, _now):
                raise RuntimeError("boom")

        w.wiring.hygiene = Boom()
        w.report(LockReportStatus.LOCKED_USER_REPORTED, NOW - timedelta(days=1))
        assert "detector pass failed" in w.wiring.run(NOW)
        assert w.q("SELECT outcome FROM lock_claim_checks") == [{"outcome": "baseline"}]

    def test_the_detectors_import_nothing_that_can_write_to_a_lock(self) -> None:
        for path in (ROOT / "infractions").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
                    assert not any(n.startswith(("chaster_execution", "release_engine", "rules_engine", "penalty_engine")) for n in names), (path.name, names)

    def test_the_only_new_chaster_call_is_a_get(self) -> None:
        source = (ROOT / "chaster" / "lock_client.py").read_text(encoding="utf-8")
        body = source[source.index("def get_temporary_opening"):source.index("def get_lock_history")]
        assert '"GET", TEMPORARY_OPENING_URL' in body and "POST" not in body


def test_the_excuse_covers_a_freeze_that_already_ended(tmp_path) -> None:
    """Retroactive use of an Emergency Override is the thing that must never happen (3.10), so an override that was resolved in the meantime still excuses."""
    w = World(tmp_path)
    engine = make_penalty_engine(w.core)
    with w.core.raw_connection() as conn:
        conn.execute("INSERT INTO penalty_windows (id, created_at, status, base_duration_hours, extensions_hours, accumulated_active_hours, active_period_started_at, max_target_hours) "
                     "VALUES ('p', ?, 'active', 24, 0, 0, ?, 336)", (iso(NOW), iso(NOW)))
        conn.commit()
    engine.emergency_freeze("p", now=NOW + timedelta(minutes=5))
    engine.resume("p", FreezeReason.EMERGENCY_OVERRIDE, now=NOW + timedelta(minutes=30))
    assert w.excuses.reason(USER, NOW, NOW + timedelta(minutes=10)) == "emergency_override"
    assert w.excuses.reason(USER, NOW + timedelta(hours=2), NOW + timedelta(hours=3)) is None


class TestAReleaseNeverOpened:
    """Owner, 2026-11-17: the judge read "I was never unlocked" against "release confirmed" and said not explained. The lock readings decide it, in code."""

    def _overrun(self, w, stayed):
        w.signals._stayed_locked = stayed
        start, end = NOW - timedelta(hours=3), NOW - timedelta(minutes=50)
        with w.core.transaction() as tx:
            w.signals.raise_in_transaction(tx, user_id=USER, kind=SignalKind.RELEASE_WINDOW_OVERRUN, subject_id="auth-1", trust_domain=DOMAIN,
                                           detail="No verification picture within the 2-hour window after a release.", wearer_text="Why?", now=NOW,
                                           facts="Release confirmed.", window=(start, end))
        return w.q("SELECT id, incident_id FROM infraction_signals")[0]

    def _explain(self, w, signal, text, at):
        w.at = at
        w.dm.press(discord_user_id="42", action="explain", ident=signal["id"])
        return w.signals.capture(USER, text, at)

    def test_a_lock_that_stayed_locked_clears_it_without_the_model(self, tmp_path) -> None:
        w = World(tmp_path)
        seen = []
        signal = self._overrun(w, lambda a, b: seen.append((a, b)) or True)
        reply = self._explain(w, signal, "I was never unlocked in the first place", NOW + timedelta(hours=1))
        assert w.model.prompts == [] and "stayed locked" in reply.text and w.status() == [("release_window_overrun", "cleared")]
        assert w.q("SELECT cleared_reason FROM infraction_signals")[0]["cleared_reason"] == "never_opened"
        assert seen[0] == (NOW - timedelta(hours=3), NOW - timedelta(minutes=50))
        w.advance(NOW + GRACE * 3)
        assert w.incidents() == []

    def test_an_already_judged_finding_is_cleared_before_it_counts(self, tmp_path) -> None:
        w = World(tmp_path)
        answer = [None]
        signal = self._overrun(w, lambda a, b: answer[0])
        w.model.replies = [verdict("not_explained")]
        self._explain(w, signal, "I was never unlocked", NOW + timedelta(hours=1))
        assert w.status() == [("release_window_overrun", "decided")]
        answer[0] = True
        w.advance(NOW + timedelta(hours=1) + APPEAL_WINDOW + timedelta(minutes=1))
        assert w.incidents() == [] and w.status() == [("release_window_overrun", "cleared")]

    @pytest.mark.parametrize("reading", [False, None, RuntimeError("db")])
    def test_an_opened_or_unknown_lock_still_counts(self, tmp_path, reading) -> None:
        w = World(tmp_path)

        def stayed(a, b):
            if isinstance(reading, Exception):
                raise reading
            return reading

        signal = self._overrun(w, stayed)
        w.model.replies = [verdict("not_explained")]
        self._explain(w, signal, "I was never unlocked", NOW + timedelta(hours=1))
        w.advance(NOW + timedelta(hours=1) + APPEAL_WINDOW + timedelta(minutes=1))
        assert w.status() == [("release_window_overrun", "confirmed")]


class TestClaudeCommands:
    """Owner, 2026-12-01 (claude_ops `finding-clear` / `finding-count`): Claude decides any open finding on the records."""

    def test_clear_closes_an_open_finding_and_tells_him(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = TestTheSystemDecides()._signal(w)
        assert w.signals.clear_by_claude(signal["id"], reason="The bot delivered it late.", now=NOW + timedelta(minutes=5))
        assert w.status() == [("hygiene_duration", "cleared")]
        assert not w.signals.clear_by_claude(signal["id"], reason="again", now=NOW + timedelta(minutes=6))
        w.advance(NOW + GRACE * 3)
        assert w.incidents() == []

    def test_count_decides_an_open_finding_as_not_explained(self, tmp_path) -> None:
        w = World(tmp_path)
        signal = TestTheSystemDecides()._signal(w)
        assert w.signals.count_by_claude(signal["id"], reason="The records show no outage.", now=NOW + timedelta(minutes=5))
        assert w.status() == [("hygiene_duration", "decided")]
        assert not w.signals.count_by_claude(signal["id"], reason="again", now=NOW + timedelta(minutes=6))


class TestAnExemptionExcusesAMissedTaskOnlyInItsLastHour:
    """D195 (owner, 2026-12-12, yes): an exemption that ended early in a missed task's window does not excuse it; one still running in its last
    hour does. Other findings keep the overlap rule. Invented times."""

    def _missed(self, w, ended_after: timedelta):
        start = NOW - timedelta(hours=7)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_at, expires_at, ended_at) "
                         "VALUES ('x', ?, 'ended', ?, 'exemption', 24, ?, ?, ?)",
                         (USER, iso(start - timedelta(hours=2)), iso(start - timedelta(hours=2)), iso(start + timedelta(hours=22)), iso(start + ended_after)))
            conn.commit()
        with w.core.transaction() as tx:
            w.signals.raise_in_transaction(tx, user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="task-1", trust_domain=DOMAIN,
                                           detail="Today's task failed.", wearer_text="Why?", now=NOW, facts="Task: a workout. Assigned; missed",
                                           window=(start, NOW))
        signal = w.q("SELECT id FROM infraction_signals")[0]
        w.at = NOW + timedelta(hours=1)
        w.dm.press(discord_user_id="42", action="explain", ident=signal["id"])
        return w.signals.capture(USER, "I was out with friends.", NOW + timedelta(hours=1))

    def test_an_exemption_that_ended_early_in_the_window_is_no_excuse(self, tmp_path) -> None:
        w = World(tmp_path)
        w.model.replies = [verdict("explained")]
        reply = self._missed(w, timedelta(minutes=40))
        assert "covered" not in reply.text and w.model.prompts != []
        assert w.q("SELECT cleared_reason FROM infraction_signals")[0]["cleared_reason"] != "exemption"

    def test_one_still_running_in_the_last_hour_excuses_it(self, tmp_path) -> None:
        w = World(tmp_path)
        reply = self._missed(w, timedelta(hours=6, minutes=30))
        assert "without consequence" in reply.text and w.model.prompts == []
        assert w.q("SELECT status, cleared_reason FROM infraction_signals") == [{"status": "cleared", "cleared_reason": "exemption"}]

    def test_a_full_workout_gets_the_two_hours_it_takes(self, tmp_path) -> None:
        """Owner, same day: "The longer ones take me about hour and a half"."""
        from obedience.naming import time_needed
        w = World(tmp_path)
        w.signals.task_needs = lambda task_id: time_needed({"catalog_key": "training:legs_b"} if task_id == "task-1" else None)
        reply = self._missed(w, timedelta(hours=5, minutes=30))          # it ended 90 minutes before the deadline
        assert "without consequence" in reply.text and w.model.prompts == []
        assert time_needed({"catalog_key": "training:upper_short"}) is None and time_needed({"catalog_key": "ask"}) is None

    def test_a_short_task_keeps_the_hour(self, tmp_path) -> None:
        w = World(tmp_path)
        w.signals.task_needs = lambda task_id: None
        w.model.replies = [verdict("explained")]
        self._missed(w, timedelta(hours=5, minutes=30))
        assert w.model.prompts != []

    def test_other_findings_keep_the_overlap(self, tmp_path) -> None:
        w = World(tmp_path)
        with w.core.raw_connection() as conn:
            conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_at, expires_at, ended_at) "
                         "VALUES ('x', ?, 'ended', ?, 'exemption', 24, ?, ?, ?)",
                         (USER, iso(NOW - timedelta(hours=9)), iso(NOW - timedelta(hours=9)), iso(NOW + timedelta(hours=15)), iso(NOW - timedelta(hours=6))))
            conn.commit()
        start = NOW - timedelta(hours=7)
        assert Excuses(w.core).reason(USER, start, NOW) == "exemption"
        assert Excuses(w.core).reason(USER, start, NOW, exemption_from=NOW - timedelta(hours=1)) is None
