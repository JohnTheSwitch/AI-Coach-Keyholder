"""D278: a notice that has not gone out can be taken back, and a finding withdrawn before its question went out sends nothing."""

from __future__ import annotations

import io
from types import SimpleNamespace

from cli import main as cli
from infractions.signals import withdraw_finding
from notifications.queue import NotificationQueue
from tests.exemptions.test_partner_release import NOW, U, PipelineWorld, rows


def test_a_waiting_notice_is_listed_and_taken_back(tmp_path, monkeypatch) -> None:
    w = PipelineWorld(tmp_path)
    NotificationQueue(core=w.core).enqueue(user_id=U, kind="settings", dedupe_key="late:1", text="Not on demand.", now=NOW)
    monkeypatch.setattr(cli, "_wearer_db", lambda args, out, sources=None: (w.core, U, "tenant_fox"))

    def call(**kw):
        out = io.StringIO()
        code = cli.run_notice_withdraw(SimpleNamespace(**({"key": None, "reason": None, "yes": False} | kw)), out=out, now=lambda: NOW)
        return code, out.getvalue()

    before = len(rows(w.core, "SELECT 1 AS x FROM notifications"))
    code, text = call()
    assert code == 0 and "late:1" in text and "Not on demand." in text
    assert call(key="late:1")[0] == 3 and len(rows(w.core, "SELECT 1 AS x FROM notifications")) == before
    assert call(key="late:1", reason="wrong", yes=True)[0] == 0
    assert rows(w.core, "SELECT 1 AS x FROM notifications WHERE dedupe_key = 'late:1'") == []
    assert call(key="late:1", reason="wrong", yes=True)[0] == 3


def test_a_finding_they_never_heard_of_is_withdrawn_silently(tmp_path) -> None:
    w = PipelineWorld(tmp_path)
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO infraction_signals (id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, created_at) "
                   "VALUES ('sig', ?, 'exemption_overrun', 'rel', 'hygiene', 'Relocked late.', 'waiting', ?, 'inc', ?)", (U, NOW.isoformat(), NOW.isoformat()))
    NotificationQueue(core=w.core).enqueue(user_id=U, kind="infraction_wearer", dedupe_key="infraction:wearer:sig", text="What happened?", now=NOW)
    assert withdraw_finding(w.core, "sig", reason="It was agreed.", now=NOW)
    assert rows(w.core, "SELECT 1 AS x FROM notifications WHERE dedupe_key LIKE 'infraction:%:sig'") == []
