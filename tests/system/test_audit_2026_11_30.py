"""Audit of 2026-11-30 (owner: "use the tokens to get this system to be better"): what the read-only audits found and what changed."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from infractions.signals import GRACE, SignalKind
from memory_system.working_memory import InMemoryWorkingMemory
from tests.infractions.test_detectors import DOMAIN, USER, World
from tests.lines.test_lines import NOW, rows


def test_an_old_reply_is_not_fed_back_word_for_word() -> None:
    """Live, 2026-11-30: an 11-hour-old invented "you still need to send me a photo" came back and was repeated."""
    now = datetime(2026, 11, 30, 8, 47, tzinfo=timezone.utc)
    memory = InMemoryWorkingMemory(max_exchanges_per_subject=10, max_characters_per_subject=8000, clock=lambda: now, max_age=timedelta(hours=36))
    memory.commit_exchange(subject_key="u", user_content="I came", assistant_content="Send me that photo.", at=now - timedelta(hours=11))
    memory.commit_exchange(subject_key="u", user_content="Workout today?", assistant_content="Yes.", at=now - timedelta(minutes=5))
    turns = [t.content for t in memory.read(subject_key="u").turns]
    assert "photo" not in turns[1] and "11 hours ago" in turns[1] and turns[3] == "Yes."


def test_a_question_held_for_quiet_hours_keeps_its_full_time(tmp_path) -> None:
    """Owner, 2026-11-30 ("Clock starts on delivery")."""
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s1", trust_domain=DOMAIN, now=NOW, detail="d",
                           wearer_text="What happened?", facts="f", window=(NOW, NOW))
    with w.core.raw_connection() as conn:                       # the delivery loop held it for the night
        conn.execute("UPDATE notifications SET held_since = ? WHERE dedupe_key LIKE 'infraction:wearer:%'", (NOW.isoformat(),))
        conn.commit()
    later = NOW + GRACE + timedelta(hours=1)
    w.advance(later)
    signal = rows(w.core, "SELECT status, review_after FROM infraction_signals")[0]
    assert signal["status"] == "waiting" and signal["review_after"] >= (later + GRACE - timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
    with w.core.raw_connection() as conn:                       # delivered: his 12 hours run from now on
        conn.execute("UPDATE notifications SET status = 'delivered'")
        conn.commit()
    w.advance(later + GRACE + timedelta(minutes=5))
    assert rows(w.core, "SELECT status FROM infraction_signals")[0]["status"] != "waiting"


def test_a_caged_orgasm_token_does_not_reset_earning_the_release(tmp_path) -> None:
    from release_engine.caged import charge_in_transaction
    from release_engine.service import ReleaseEngine
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    with core.transaction() as tx:
        charge_in_transaction(tx, user_id="u", incident_id="i1", now=NOW)
    assert ReleaseEngine.get_last_spend_at(type("S", (), {"_core": core})(), "u") is None


def test_a_tamper_finding_is_claudes_to_review(tmp_path) -> None:
    """Owner, 2026-11-30: "these should be handled by you ... it will be an incident if Claude doesn't approve a mistake" (48 h)."""
    from infractions.signals import CLAUDE_REVIEW, get_open_tamper_findings
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="dirty:1", trust_domain=DOMAIN, now=NOW,
                           detail="The bot started with uncommitted changes to its code.", wearer_text="Did you change me?", facts="f")
    # Owner, 2026-12-06 ("There is a lot of messages from discord that I don't think I need to get"): no DM when raised or confirmed.
    assert rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'infraction:%'") == []
    sid = get_open_tamper_findings(w.core)[0]["id"]
    assert "Claude's to review" in w.signals.press(user_id=USER, signal_id=sid, action="explain", now=NOW).text
    w.advance(NOW + timedelta(hours=13))
    assert rows(w.core, "SELECT status FROM infraction_signals")[0]["status"] == "waiting"         # not the 12 hours of a question
    assert w.signals.review_by_claude(sid, confirmed=True, reason="My own uncommitted work.", now=NOW + timedelta(hours=14)) == "cleared"
    assert rows(w.core, "SELECT status, cleared_reason FROM infraction_signals")[0] == {"status": "cleared", "cleared_reason": "claude_confirmed"}
    assert get_open_tamper_findings(w.core) == []
    assert rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'infraction:%'") == []


def test_he_hears_of_a_tamper_finding_only_when_it_counts_and_then_what_it_was(tmp_path) -> None:
    """Owner, 2026-12-06 (chose "Claude's review notices"): a rejected or unconfirmed finding is the only DM, and it says what it was."""
    from infractions.signals import CLAUDE_REVIEW, get_open_tamper_findings
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="history:1", trust_domain=DOMAIN, now=NOW,
                           detail="The bot's stored history changed while it was not running.", wearer_text="Did you edit my database?", facts="f")
    sid = get_open_tamper_findings(w.core)[0]["id"]
    assert w.signals.review_by_claude(sid, confirmed=False, reason="A token row was typed in at 03:12.", now=NOW + timedelta(hours=1)) == "counts"
    [text] = [r["text"] for r in rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'infraction:%'")]
    assert text.startswith("The bot's stored history changed") and "did not confirm it: A token row" in text
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="dirty:9", trust_domain=DOMAIN, now=NOW,
                           detail="The bot started with uncommitted changes to its code.", wearer_text="Did you change me?", facts="f")
    w.advance(NOW + CLAUDE_REVIEW + timedelta(minutes=1))
    texts = [r["text"] for r in rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'infraction:silence:%'")]
    assert texts == ["The bot started with uncommitted changes to its code.\nClaude didn't confirm it within 48 hours, so it counts as an incident in two hours."]


def test_an_unconfirmed_tamper_finding_counts_after_48_hours(tmp_path) -> None:
    from infractions.signals import CLAUDE_REVIEW
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="dirty:2", trust_domain=DOMAIN, now=NOW,
                           detail="The bot started with uncommitted changes to its code.", wearer_text="Did you change me?", facts="f")
    w.advance(NOW + CLAUDE_REVIEW + timedelta(minutes=1))
    assert rows(w.core, "SELECT status, verdict, rule_group_id FROM infraction_signals")[0] == {
        "status": "decided", "verdict": "silence", "rule_group_id": "SYSTEM_TAMPERING"}
    w.advance(NOW + CLAUDE_REVIEW + timedelta(hours=3))
    assert rows(w.core, "SELECT status FROM infraction_signals")[0]["status"] == "confirmed"


def test_a_token_added_while_the_bot_was_off_is_noticed(tmp_path) -> None:
    """Brat gaps, 2026-11-30: only the events and the Trust evidence were fingerprinted; a token row typed into the database went unseen."""
    from tamper_watch.service import TamperWatch
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    watch = TamperWatch(core, repo=tmp_path, git=lambda *a: None, raise_finding=lambda f, n: None, last_alive=NOW, booted_at=NOW + timedelta(hours=1))
    watch.snapshot(NOW)
    assert watch._findings(NOW + timedelta(hours=1)) == []
    with core.raw_connection() as conn:                         # typed in while the bot was off
        conn.execute("INSERT INTO token_ledger (id, user_id, delta, entry_type, reason_code, created_at) VALUES ('t1', 'u', 1, 'earn', 'x', ?)",
                     ((NOW + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),))
        conn.commit()
    found = watch._findings(NOW + timedelta(hours=1))
    assert found and "token ledger" in found[0].facts


def test_a_late_health_button_is_cleared_and_goes_to_claude(tmp_path) -> None:
    from infractions.signals import get_health_excuses, get_open_tamper_findings
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.OBEDIENCE_MISSED, subject_id="s9", trust_domain=DOMAIN, now=NOW, detail="Task failed.",
                           wearer_text="What happened?", facts="f", window=(NOW, NOW))
    sid = rows(w.core, "SELECT id FROM infraction_signals")[0]["id"]
    with w.core.raw_connection() as conn:                       # he lost: decided as not explained
        conn.execute("UPDATE infraction_signals SET status = 'decided', verdict = 'not_explained', confirm_after = ? WHERE id = ?",
                     ((NOW + timedelta(hours=2)).isoformat(), sid))
        conn.commit()
    assert w.signals.clear_as_health(user_id=USER, signal_id=sid, now=NOW + timedelta(minutes=30))
    review = get_open_tamper_findings(w.core)
    assert len(review) == 1 and review[0]["claude_review"] == "late_health"
    assert get_health_excuses(w.core, USER, "2000", "3000")                       # counted (G2)
    assert w.signals.review_by_claude(review[0]["id"], confirmed=False, reason="Not credible after losing.", now=NOW + timedelta(hours=1)) == "counts"
    assert rows(w.core, "SELECT rule_group_id FROM infraction_signals WHERE id = ?", review[0]["id"])[0]["rule_group_id"] == "FALSE_HEALTH_CLAIM"


def test_a_negated_health_word_is_no_health_claim() -> None:
    from infractions.judge import is_health_or_safety
    assert is_health_or_safety("my skin was irritated") and is_health_or_safety("I had a fever")
    assert not is_health_or_safety("no skin problem, I just forgot") and not is_health_or_safety("it wasn't a health thing")


def test_the_task_question_is_answered_from_the_records() -> None:
    """Live, 2026-11-30 16:52: "What is the obedience task today?" got tool jargon from the model."""
    from application.natural_queries import read_only_command
    from application.reply_guard import reveals_internals
    for q in ("What is the obedience task today?", "what's my task", "What are my tasks today?", "what do I have to do today"):
        assert read_only_command(q) == "task active", q
    assert reveals_internals("I don't have the function that answers the prompt. The provided functions only include get_chaster_status")


def test_a_waiting_sheet_steps_aside_unless_a_photo_is_in(tmp_path) -> None:
    """Owner, 2026-11-30 ("make it go ahead of the lines")."""
    from types import SimpleNamespace
    from lines.service import LineService
    from tests.lines.test_lines import assign, core as make_core
    core = make_core(tmp_path)
    lines = LineService(core, user_id="wearer")
    assign(lines, core, "penalty_warning.recorded", incident="inc-1")
    with core.raw_connection() as conn:
        conn.execute("UPDATE line_assignments SET lock_id = 'lock', task_id = 'task-1'")
        conn.commit()
    entries, unassigned = {}, []
    lines.paper = SimpleNamespace(chaster=SimpleNamespace(task_entry=lambda lock, tid: entries.get(tid), unassign=lambda lock: unassigned.append(lock)),
                                  halted=lambda: False, lock_id=lambda now: "lock", slot_taken=lambda: False)
    entries["task-1"] = {"status": "pending"}
    assert not lines.yield_sheet("lock", "task-1", NOW) and unassigned == []          # a photo is in: it stays
    entries.clear()
    assert lines.yield_sheet("lock", "task-1", NOW) and unassigned == ["lock"]
    assert rows(core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'lines:yielded:%'") == []   # owner, 2026-12-06: no DM
    assert rows(core, "SELECT task_id, status FROM line_assignments")[0] == {"task_id": None, "status": "open"}
    assert lines.open_lines("wearer") == 20                                            # still owed


def test_a_rejection_corrected_before_its_notice_went_out_takes_it_back(tmp_path) -> None:
    """D270: a review rejected by mistake and then confirmed leaves no "it counts" notice waiting."""
    from infractions.signals import get_open_tamper_findings
    w = World(tmp_path)
    w.signals.raise_signal(user_id=USER, kind=SignalKind.TAMPERING, subject_id="history:2", trust_domain=DOMAIN, now=NOW,
                           detail="The bot's stored history changed while it was not running.", wearer_text="Did you edit my database?", facts="f")
    sid = get_open_tamper_findings(w.core)[0]["id"]
    assert w.signals.review_by_claude(sid, confirmed=False, reason="Picked in error.", now=NOW) == "counts"
    assert w.signals.review_by_claude(sid, confirmed=True, reason="It was the bot's own write.", now=NOW) == "cleared"
    assert rows(w.core, "SELECT text FROM notifications WHERE dedupe_key LIKE 'infraction:%'") == []
    assert w.signals.review_by_claude(sid, confirmed=True, reason="Again.", now=NOW) is None


def test_lines_the_bot_grew_itself_are_not_tampering_and_a_lowered_count_is(tmp_path) -> None:
    """D270: the growth after a day without lines, then a restart before the next fingerprint, was reported as edited history."""
    from tamper_watch.service import TamperWatch
    from tests.lines.test_lines import core as make_core
    core = make_core(tmp_path)
    watch = TamperWatch(core, repo=tmp_path, git=lambda *a: None, raise_finding=lambda f, n: None)
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO line_assignments (id, user_id, incident_id, sentence, required, status, created_at) "
                     "VALUES ('l1', 'u', 'i1', 's', 40, 'open', '2026-12-01T00:00:00Z')")
        conn.commit()
    watch.snapshot(NOW)
    with core.raw_connection() as conn:
        conn.execute("UPDATE line_assignments SET required = required + 10, grown = 10")
        conn.commit()
    assert watch._findings(NOW) == []
    with core.raw_connection() as conn:
        conn.execute("UPDATE line_assignments SET required = 5")
        conn.commit()
    found = watch._findings(NOW)
    assert found and "lines owed" in found[0].facts
