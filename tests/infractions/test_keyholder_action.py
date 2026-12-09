"""D139 (owner, 2026-12-07: "I don't like that the window is open. It's a way to do something unauthorized to my lock"; chose "Detect + hide
window"): what is done to his lock as the keyholder and the bot did not do is a KEYHOLDER_ACTION finding (SYSTEM_TAMPERING)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from infrastructure.time_format import iso
from infractions.keyholder_action import MATCH, SKEW, WATCH_FROM, BotWork, KeyholderActionWatch, keyholder_actions
from infractions.signals import EVIDENCE, RULE_GROUPS, SignalKind
from tests.system.test_single_account import core  # noqa: F401  (the fixture)

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
LOCK = "lock-1"
ROOT = Path(__file__).parent.parent.parent
NONE = BotWork()


def entry(at, kind="lock_unfrozen", role="keyholder", entry_id=None):
    return {"_id": entry_id or f"{kind}-{at:%H%M}", "type": kind, "role": role, "createdAt": iso(at)}


class TestWhatCounts:
    def test_what_the_bot_did_not_do_counts(self) -> None:
        at = NOW - timedelta(hours=1)
        history = [entry(at), entry(at, "time_changed"), entry(at, "temporary_opening_opened"), entry(at, "extension_updated"),
                   entry(at, "lock_unlocked"), entry(at, "max_limit_date_changed"), entry(at, "lock_deleted"), entry(at, "keyholder_resigned"),
                   entry(at, "lock_converted_to_self_lock"), entry(at, "keyholder_trusted")]
        assert [k for _id, _at, k in keyholder_actions(history, NONE, WATCH_FROM)] == [e["type"] for e in history]

    def test_the_bots_own_work_does_not(self) -> None:
        at = NOW - timedelta(hours=1)
        work = BotWork(freezes=[at - timedelta(minutes=2)], time_removals=[at + timedelta(minutes=1)], openings=[at - SKEW + timedelta(seconds=5)],
                       extension_edits=[at - MATCH + timedelta(seconds=5)])
        history = [entry(at), entry(at, "time_changed"), entry(at, "temporary_opening_opened"), entry(at, "extension_updated")]
        assert keyholder_actions(history, work, WATCH_FROM) == []

    def test_a_bot_action_far_away_explains_nothing(self) -> None:
        at = NOW - timedelta(hours=1)
        work = BotWork(freezes=[at - timedelta(minutes=30)], time_removals=[at - timedelta(hours=2)], openings=[at - timedelta(hours=1)])
        assert len(keyholder_actions([entry(at), entry(at, "time_changed"), entry(at, "temporary_opening_opened")], work, WATCH_FROM)) == 3

    def test_not_his_or_not_watched(self) -> None:
        at = NOW - timedelta(hours=1)
        history = [entry(at, role="wearer"), entry(at, role="extension"), entry(at, "lock_frozen"), entry(at, "tasks_task_assigned"),
                   entry(at, "verification_picture_submitted"), entry(WATCH_FROM - timedelta(minutes=1)), {"type": "lock_unfrozen", "role": "keyholder"}, "x"]
        assert keyholder_actions(history, NONE, WATCH_FROM) == []


def watch(core, history, first_seen=None):
    from infractions.excuses import Excuses
    from infractions.judge import ExplanationJudge
    from infractions.signals import InfractionSignals
    signals = InfractionSignals(core.db_path, core=core, excuses=Excuses(core), judge=ExplanationJudge(None),
                                register_incident=lambda s, n: None, confirm_incident=lambda *a, **k: None)
    return KeyholderActionWatch(user_id="owner", trust_domain="honesty", signals=signals, lock_of=lambda now: LOCK,
                                read_history=lambda lock_id, now: history, bot_work=lambda since: NONE, first_seen=lambda lock_id: first_seen)


class TestTheWatch:
    def test_asks_once_per_entry(self, core) -> None:
        w = watch(core, [entry(NOW - timedelta(hours=1))])
        w.poll(NOW)
        w.poll(NOW + timedelta(minutes=2))
        with core.transaction() as tx:
            rows = tx.fetch_all("SELECT kind FROM infraction_signals")
            note = tx.fetch_one("SELECT text FROM notifications WHERE kind = 'infraction_wearer'")
        assert [r["kind"] for r in rows] == ["keyholder_action"]
        assert "as the keyholder" in note["text"] and "an unfreeze" in note["text"]
        assert RULE_GROUPS[SignalKind.KEYHOLDER_ACTION] == "SYSTEM_TAMPERING" and SignalKind.KEYHOLDER_ACTION in EVIDENCE

    def test_a_new_lock_counts_from_when_the_bot_first_saw_it(self, core) -> None:
        w = watch(core, [entry(NOW - timedelta(hours=1))], first_seen=NOW - timedelta(minutes=30))
        w.poll(NOW)
        with core.transaction() as tx:
            assert tx.fetch_one("SELECT 1 FROM infraction_signals") is None

    def test_a_lock_that_just_disappeared_is_read_once_more(self, core) -> None:
        w = watch(core, [])
        w.poll(NOW)                                                          # the lock is current, nothing in its history yet
        current, read = [None], []
        w._lock_of = lambda now: current[0]
        w._read_history = lambda lock_id, now: read.append(lock_id) or [entry(NOW, "lock_unlocked")]
        w.poll(NOW + timedelta(minutes=2))                                   # unlocked as the keyholder: gone from the search
        w.poll(NOW + timedelta(minutes=4))
        assert read == [LOCK]
        with core.transaction() as tx:
            assert [r["kind"] for r in tx.fetch_all("SELECT kind FROM infraction_signals")] == ["keyholder_action"]

    def test_an_unreadable_history_raises_nothing(self, core) -> None:
        def down(lock_id, now):
            raise RuntimeError("503")

        w = KeyholderActionWatch(user_id="owner", trust_domain="honesty", signals=None, lock_of=lambda now: LOCK, read_history=down,
                                 bot_work=lambda since: NONE)
        assert w.poll(NOW) == ["keyholder-action: history unreadable"]


class TestTheBotsWork:
    def test_time_removals_and_openings_are_read(self, core) -> None:
        from chaster_execution.single_account_check import get_bot_time_removals
        from exemptions.service import get_exemption_openings
        assert get_bot_time_removals(core, NOW - timedelta(days=1)) == [] and get_exemption_openings(core, iso(NOW - timedelta(days=1))) == []


def test_wired_for_two_accounts_and_the_window_hides() -> None:
    wiring = (ROOT / "infractions" / "wiring.py").read_text(encoding="utf-8")
    assert "elif want_signals or want_hygiene or want_claims:" in wiring and "KeyholderActionWatch(" in wiring
    assert "bot_keyholder_work=bot_keyholder_work(core)" in (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8")
    script = (ROOT / "windows" / "keyholder_browser.ps1").read_text(encoding="utf-8")
    assert "[switch]$Show" in script and "Set-KeyholderWindow $false 30" in script


class TestOneAct:
    """D144 (owner, 2026-12-08: "I approve: Two incidents for one act"; live: an extension changed, then an opening, 8 seconds apart)."""

    def test_entries_close_together_are_one_finding(self, core) -> None:
        at = NOW - timedelta(hours=5)
        w = watch(core, [entry(at, "extension_updated"), entry(at + timedelta(seconds=8), "temporary_opening_opened"),
                         entry(at + timedelta(minutes=40), "lock_unfrozen")])
        w.poll(NOW)
        w.poll(NOW + timedelta(minutes=2))
        with core.transaction() as tx:
            rows = tx.fetch_all("SELECT subject_id, facts FROM infraction_signals ORDER BY created_at, subject_id")
            notes = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind = 'infraction_wearer'")]
        assert len(rows) == 2                                             # the opening act, and the unfreeze 40 minutes later
        assert any("an extension changed, then an opening" in n for n in notes)
        assert any("One act (D144)" in r["facts"] and "temporary_opening_opened" in r["facts"] for r in rows)

    def test_grouping_is_by_the_gap_to_the_previous_entry(self) -> None:
        from infractions.keyholder_action import ONE_ACT, group_acts
        t = NOW
        acts = [("a", t, "x"), ("b", t + ONE_ACT - timedelta(seconds=1), "x"), ("c", t + 2 * ONE_ACT - timedelta(seconds=2), "x"),
                ("d", t + 3 * ONE_ACT + timedelta(minutes=5), "x")]
        assert [[i for i, _a, _k in g] for g in group_acts(list(reversed(acts)))] == [["a", "b", "c"], ["d"]]


class TestHealthOnTheLock:
    """D145-D146 (owner, 2026-12-08: "Yes, I want the changes"): health on a keyholder action goes to Claude's review; the button asks
    which finding first, and "No" changes nothing."""

    def test_the_button_asks_first_and_a_lock_finding_goes_to_review(self, core) -> None:
        w = watch(core, [entry(NOW - timedelta(hours=1), "temporary_opening_opened")])
        w.poll(NOW)
        signals = w._signals
        with core.transaction() as tx:
            sid = tx.fetch_one("SELECT id FROM infraction_signals")["id"]
            user = tx.fetch_one("SELECT user_id FROM infraction_signals")["user_id"]
        ask = signals.press(user_id=user, signal_id=sid, action="health", now=NOW)
        assert "for this one" in ask.text and [a.label for a in ask.actions] == ["Yes, health or safety", "No, not this one"]
        assert "Nothing changed" in signals.press(user_id=user, signal_id=sid, action="hno", now=NOW).text
        with core.transaction() as tx:
            assert tx.fetch_one("SELECT status FROM infraction_signals WHERE id = ?", (sid,))["status"] == "waiting"
        assert "doesn't count" in signals.press(user_id=user, signal_id=sid, action="hyes", now=NOW).text
        with core.transaction() as tx:
            review = tx.fetch_one("SELECT kind, claude_review, detail FROM infraction_signals WHERE kind = 'health_claim'")
            note = tx.fetch_all("SELECT text FROM notifications WHERE text LIKE 'Cleared: health%'")
        assert review["claude_review"] == "late_health" and "on something done to your lock" in review["detail"] and len(note) == 1


def test_findings_lists_the_open_ones_with_their_buttons(core) -> None:  # noqa: F811
    """D147 (live, 2026-12-08): two cards went out as one message and a press on one took the other's Explain away; `findings` brings
    them back, and "No" on the health question gives the buttons again."""
    at = NOW - timedelta(hours=2)
    w = watch(core, [entry(at, "temporary_opening_opened"), entry(at + timedelta(hours=1), "lock_unfrozen")])
    w.poll(NOW)
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT id, user_id FROM infraction_signals ORDER BY created_at, rowid")
    user = rows[0]["user_id"]
    cards = w._signals.open_cards(user)
    assert cards.text.startswith("Your open findings:") and "1. " in cards.text and "2. " in cards.text
    assert [a.label for a in cards.actions] == ["Explain (1)", "Health (1)", "Explain (2)", "Health (2)"]
    no = w._signals.press(user_id=user, signal_id=rows[0]["id"], action="hno", now=NOW)
    assert [a.label for a in no.actions] == ["Explain", "It was a health or safety need"]
    assert w._signals.open_cards("nobody").text == "You have no open findings."


def test_a_pressed_card_keeps_the_other_cards_buttons() -> None:
    import inspect

    from bot import action_buttons
    src = inspect.getsource(action_buttons.DmActionButton.callback)
    assert "remaining_actions(interaction.message, self.ident)" in src and "edit(view=None)" not in src
