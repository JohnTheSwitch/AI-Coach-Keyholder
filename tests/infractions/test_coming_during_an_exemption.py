"""D196 (owner, 2026-12-13, yes): coming while the cage is off for an exemption counts like coming while locked; a hygiene break and a release
stay as they were. The model is told the cage is off, and a confession is read in each of several quick messages. Invented words, no network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conversation_engine.context_providers.held_lock_provider import HeldLockContextProvider
from conversation_engine.prompt_builder import _render_held_lock
from exemptions.service import get_opening_for_context
from infractions.signals import EXEMPTION_ORGASM_DETAIL, SignalKind
from system.self_report_wiring import make_self_reports, opening_allows_coming
from tests.infractions.test_caged_orgasm import Signals
from tests.lines.test_lines import NOW, core as make_core

USER = "u"


def test_only_an_exemption_opening_makes_coming_count() -> None:
    assert opening_allows_coming("hygiene") and opening_allows_coming("hygiene_health")
    assert not opening_allows_coming("exemption") and not opening_allows_coming(None)


def test_the_card_says_the_cage_was_off_for_an_exemption() -> None:
    signals = Signals()
    offer, check = make_self_reports(signals, hygiene_domain="hygiene", routine_domain="routine", released_now=lambda now: False,
                                     exemption_open=lambda now: True)
    card = offer(USER, "I came", NOW)
    assert card is not None and "cage was off for an exemption" in card[0] and "two during a Penalty Window" in card[0]
    assert signals.offers[0]["kind"] is SignalKind.CAGED_ORGASM and signals.offers[0].get("detail") == EXEMPTION_ORGASM_DETAIL
    assert check("I came", NOW) == "caged"


def test_the_model_hears_of_a_confession_only_when_coming_counts() -> None:
    signals = Signals()
    _offer, check = make_self_reports(signals, hygiene_domain="hygiene", routine_domain="routine", released_now=lambda now: True)
    assert check("I came", NOW) is None and check("How was your day?", NOW) is None
    assert check("I came") == "caged"                                     # no time given: the reading alone


def _exemption(core, *, kind: str, expires_at: datetime, status: str = "approved") -> None:
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_at, expires_at, opened_at) "
                     "VALUES ('x', ?, ?, ?, ?, 3, ?, ?, ?)", (USER, status, NOW.isoformat(), kind, NOW.isoformat(), expires_at.isoformat(), NOW.isoformat()))
        conn.commit()


def test_the_model_is_told_the_cage_is_off_and_until_when(tmp_path) -> None:
    core = make_core(tmp_path)
    _exemption(core, kind="exemption", expires_at=NOW + timedelta(hours=3))
    clock = lambda at: at.strftime("%H:%M")
    opening = get_opening_for_context(core, USER, NOW, clock)
    assert opening == {"kind": "exemption", "until": clock(NOW + timedelta(hours=3)), "overdue": False}
    locked = type("Obs", (), {"status": type("S", (), {"value": "locked"})(), "is_frozen": True})()
    fragment = HeldLockContextProvider(get_latest=lambda: locked, opening=lambda u, now: get_opening_for_context(core, u, now, clock)).provide_context(
        subject_key=USER, now=NOW)
    text = _render_held_lock(fragment.data)
    assert "the cage is OFF right now for an approved exemption" in text and "Never say the cage is on" in text and "IS locked" not in text
    assert "counts like coming while locked" in text
    late = get_opening_for_context(core, USER, NOW + timedelta(hours=4), clock)
    assert late["overdue"] and "has not relocked it yet" in _render_held_lock({"status": "locked", "opening": late})


def test_a_hygiene_break_is_named_and_carries_no_coming_rule(tmp_path) -> None:
    core = make_core(tmp_path)
    _exemption(core, kind="hygiene", expires_at=NOW + timedelta(minutes=30))
    opening = get_opening_for_context(core, USER, NOW, lambda at: "12:30")
    text = _render_held_lock({"status": "locked", "opening": opening})
    assert "a hygiene break, until 12:30" in text and "coming" not in text


def test_an_ended_exemption_is_not_an_opening(tmp_path) -> None:
    core = make_core(tmp_path)
    _exemption(core, kind="exemption", expires_at=NOW + timedelta(hours=3), status="ended")
    assert get_opening_for_context(core, USER, NOW, lambda at: "x") is None
    assert HeldLockContextProvider(get_latest=lambda: None, opening=lambda u, now: None).provide_context(subject_key=USER, now=NOW) is None


def test_quick_messages_are_each_read_for_a_confession() -> None:
    """Live, 2026-12-12: two quick messages were joined, and the joined text read as no confession at all."""
    from types import SimpleNamespace
    from application.service import CAGED_CONFESSION_NOTE, ApplicationService
    service = ApplicationService.__new__(ApplicationService)
    service.confession_check = lambda text, now=None: "caged" if text == "I came" else None
    service.self_reports = lambda user_id, text, now: ("Owning up?", ()) if text == "I came" else None
    seen = {}

    class Engine:
        def generate_response(self, **kwargs):
            seen.update(kwargs)
            raise RuntimeError("stop")
    service._conversation_engine = Engine()
    service._just_said = lambda *a: None
    incoming = SimpleNamespace(text="I came\n\nI'm sorry", received_at=NOW)
    service._converse(SimpleNamespace(id=USER), SimpleNamespace(identity_id="x"), incoming, None, False, None, parts=["I came", "I'm sorry"])
    assert seen["extra_system_context"] == CAGED_CONFESSION_NOTE
    from application.models import OutgoingMessage
    reply = service._with_self_report(OutgoingMessage(text="Hm."), USER, "I came\n\nI'm sorry", NOW, parts=["I came", "I'm sorry"])
    assert "Owning up?" in reply.text


def test_an_earlier_message_gets_its_card_with_a_fixed_cost(tmp_path) -> None:
    """Owner, 2026-12-13: what happened before the rule counts as 1 token, not 2 (Claude's `caged-offer`). Invented words and times."""
    from claude_ops.service import enqueue, get_recent_commands
    from infractions.signals import get_token_cost_in_transaction
    from system.claude_ops_wiring import build_claude_ops
    from tests.infractions.test_detectors import DOMAIN, USER as OWNER, World
    w = World(tmp_path)
    ops = build_claude_ops(w.core, owner_user_id=OWNER, signals=w.signals, routine_domain=DOMAIN)
    said = (NOW - timedelta(hours=12)).astimezone(timezone(timedelta(hours=1))).isoformat()
    args = {"said_at": said, "statement": "I came", "during": "exemption", "tokens": "1"}
    enqueue(w.core, command="caged-offer", args=args, reason="his yes", now=NOW)
    enqueue(w.core, command="caged-offer", args=args, reason="again", now=NOW + timedelta(seconds=1))
    enqueue(w.core, command="caged-offer", args={**args, "said_at": "2026-11-04T10:00", "tokens": "3"}, reason="bad", now=NOW + timedelta(seconds=2))
    ops.run_pending(NOW + timedelta(minutes=1))
    assert [r["status"] for r in sorted(get_recent_commands(w.core), key=lambda r: r["created_at"])] == ["done", "refused", "refused"]
    signal = w.q("SELECT id, incident_id, detail, token_cost FROM infraction_signals")[0]
    assert signal["token_cost"] == 1 and signal["detail"] == EXEMPTION_ORGASM_DETAIL
    card = w.q("SELECT text FROM notifications WHERE kind = 'infraction'")[0]["text"]
    assert "you wrote: \"I came\"" in card and "while your cage was off for an exemption" in card and "costs one token" in card
    reply = w.signals.press(user_id=OWNER, signal_id=signal["id"], action="own", now=NOW + timedelta(minutes=2))
    assert "costs one token" in reply.text
    with w.core.transaction() as tx:
        assert get_token_cost_in_transaction(tx, signal["incident_id"]) == 1 and get_token_cost_in_transaction(tx, "other") is None


def test_the_fixed_cost_wins_over_the_penalty_window_rule() -> None:
    from pathlib import Path
    source = Path("system/startup.py").read_text(encoding="utf-8")
    assert "cost = get_token_cost_in_transaction(tx, p[\"incident_id\"]) or caged_cost(" in source


def _release(core, *, decided_by: str) -> None:
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_at, decided_by, expires_at, opened_at) "
                     "VALUES ('r', ?, 'approved', ?, 'exemption', 2, ?, ?, ?, ?)",
                     (USER, NOW.isoformat(), NOW.isoformat(), decided_by, (NOW + timedelta(hours=2)).isoformat(), NOW.isoformat()))
        conn.commit()


def test_a_release_is_told_as_a_release_not_an_exemption(tmp_path) -> None:
    """D242 (live, 2026-12-19): during an earned release the model heard "an approved exemption", where coming counts."""
    for decided_by in ("release", "partner"):
        core = make_core(tmp_path / decided_by)
        _release(core, decided_by=decided_by)
        opening = get_opening_for_context(core, USER, NOW, lambda at: at.strftime("%H:%M"))
        assert opening["kind"] == "release"
        text = _render_held_lock({"status": "locked", "frozen": True, "opening": opening})
        assert "his earned release" in text and "never counts against him" in text and "counts like coming while locked" not in text
        assert opening_allows_coming("release")


def test_in_force_kind_names_a_release(tmp_path) -> None:
    from exemptions.service import ExemptionService
    core = make_core(tmp_path)
    _release(core, decided_by="release")
    service = ExemptionService.__new__(ExemptionService)
    service._core = core
    assert service.in_force_kind(USER) == "release"
