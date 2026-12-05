"""D123 (owner, 2026-12-05: "When it is a self lock, the system has to be able to change the extensions how it needs"; an extension change
the bot did not make: "Finding + put back"). A real database, fake Chaster edges, no network."""

from __future__ import annotations

from datetime import timedelta

import pytest

from chaster_execution.extension_journal import ExtensionJournal, get_bot_extension_writes
from chaster_execution.models import TransportOutcome
from chaster_execution.transport import ChasterHttpTransport
from infrastructure.clock import FrozenClock
from infrastructure.time_format import iso
from infractions.self_extension_edit import MATCH, SKEW, SelfExtensionEditWatch, self_extension_edits
from tests.system.test_single_account import LOCK, NOW, core  # noqa: F401  (the fixture)

BODY = {"extensions": [{"slug": "temporary-opening", "config": {"openingTime": 900}, "mode": "non_cumulative", "regularity": 3600}]}


class Tokens:
    def call_with_token(self, user, *, now, operation):
        return operation("token")


class Sent:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, **kw):
        self.calls.append(url)
        return type("R", (), {"status_code": 201})()


class TestTheJournal:
    def test_each_edit_is_recorded_before_it_is_sent(self, core) -> None:
        send = Sent()
        t = ChasterHttpTransport(token_manager=Tokens(), keyholder_user_id="me", clock=FrozenClock(NOW), send=send, journal=ExtensionJournal(core))
        assert t.set_extensions(lock_id=LOCK, body=BODY).outcome is TransportOutcome.OK and len(send.calls) == 1
        assert get_bot_extension_writes(core, NOW - timedelta(minutes=1)) == [NOW] and get_bot_extension_writes(core, NOW + timedelta(seconds=1)) == []
        with core.transaction() as tx:
            assert tx.fetch_one("SELECT 1 FROM domain_events WHERE event_type = 'chaster_execution.extension_write_recorded'") is not None

    def test_no_record_no_edit(self) -> None:
        send = Sent()

        def broken(lock_id, at):
            raise RuntimeError("disk full")

        t = ChasterHttpTransport(token_manager=Tokens(), keyholder_user_id="me", clock=FrozenClock(NOW), send=send, journal=broken)
        assert t.set_extensions(lock_id=LOCK, body=BODY).outcome is TransportOutcome.NOT_SENT and send.calls == []

    def test_freezes_are_not_journaled(self, core) -> None:
        send = Sent()
        t = ChasterHttpTransport(token_manager=Tokens(), keyholder_user_id="me", clock=FrozenClock(NOW), send=send, journal=ExtensionJournal(core))
        t.set_frozen(lock_id=LOCK, frozen=True)
        assert get_bot_extension_writes(core, NOW - timedelta(days=1)) == []


def entry(at, *, kind="extension_updated", role="wearer", entry_id=None):
    return {"_id": entry_id or f"e-{at:%H%M}", "type": kind, "role": role, "createdAt": iso(at)}


FIRST_SEEN = NOW - timedelta(days=3)


class TestHisOwnEdits:
    def test_an_edit_the_bot_did_not_make(self) -> None:
        found = self_extension_edits([entry(NOW - timedelta(hours=1)), entry(NOW - timedelta(hours=2), kind="extension_enabled")], FIRST_SEEN, [])
        assert [(e, k) for e, _at, k in found] == [("e-1100", "extension_updated"), ("e-1000", "extension_enabled")]

    def test_not_counted(self) -> None:
        bot = [NOW - timedelta(hours=1)]
        history = [entry(NOW - timedelta(hours=1) + MATCH - timedelta(seconds=5)),          # logged just after the bot's own edit
                   entry(NOW - timedelta(hours=1) - SKEW + timedelta(seconds=5)),           # the clocks differ a little
                   entry(FIRST_SEEN - timedelta(minutes=5)),                                # setting the new lock up is his
                   entry(NOW, role="keyholder"), entry(NOW, kind="lock_frozen"), {"type": "extension_updated"}, "x"]
        assert self_extension_edits(history, FIRST_SEEN, bot) == []
        assert self_extension_edits([entry(NOW)], None, []) == []                            # a lock the bot never saw

    def test_his_edit_just_before_the_guard_put_it_back_still_counts(self) -> None:
        guard = [NOW - timedelta(hours=1)]
        assert len(self_extension_edits([entry(NOW - timedelta(hours=1, minutes=3))], FIRST_SEEN, guard)) == 1

    def test_the_watch_asks_once_per_edit(self, core) -> None:
        from infractions.excuses import Excuses
        from infractions.judge import ExplanationJudge
        from infractions.signals import InfractionSignals
        signals = InfractionSignals(core.db_path, core=core, excuses=Excuses(core), judge=ExplanationJudge(None),
                                    register_incident=lambda s, n: None, confirm_incident=lambda *a, **k: None)
        watch = SelfExtensionEditWatch(user_id="owner", trust_domain="honesty", signals=signals, lock_of=lambda now: LOCK,
                                       read_history=lambda lock_id, now: [entry(NOW - timedelta(hours=1))],
                                       first_seen=lambda lock_id: FIRST_SEEN, bot_writes=lambda since: [])
        watch.poll(NOW)
        watch.poll(NOW + timedelta(minutes=2))
        with core.transaction() as tx:
            rows = tx.fetch_all("SELECT kind FROM infraction_signals")
            note = tx.fetch_one("SELECT text FROM notifications WHERE kind = 'infraction_wearer'")
        from infractions.signals import RULE_GROUPS, SignalKind
        assert [r["kind"] for r in rows] == ["self_extension_edit"] and "did not do it" in note["text"]
        assert RULE_GROUPS[SignalKind.SELF_EXTENSION_EDIT] == "SYSTEM_TAMPERING"

    def test_an_unreadable_history_raises_nothing(self, core) -> None:
        def down(lock_id, now):
            raise RuntimeError("503")

        watch = SelfExtensionEditWatch(user_id="owner", trust_domain="honesty", signals=None, lock_of=lambda now: LOCK, read_history=down,
                                       first_seen=lambda lock_id: FIRST_SEEN, bot_writes=lambda since: [])
        assert watch.poll(NOW) == ["self-extension-edit: history unreadable"]


@pytest.mark.parametrize("path", ["system/composition.py", "system/review_consent_dm.py", "cli/main.py"])
def test_every_real_transport_that_edits_extensions_journals(path) -> None:
    """Every ChasterHttpTransport built for an extension-editing service passes a journal (the barrier's and the manual freeze's only freeze)."""
    from pathlib import Path
    text = (Path(__file__).parent.parent.parent / path).read_text(encoding="utf-8")
    built = text.count("ChasterHttpTransport(")
    journaled = text.count("journal=")
    assert journaled >= {"system/composition.py": 3, "system/review_consent_dm.py": 1, "cli/main.py": 2}[path] and built - journaled <= 1
