"""D162 (owner, 2026-12-10: "Just turn off picture verification for him"): a wearer whose tasks need no photo. The Chaster task asks for none, no
task text mentions one, and "Done" counts; not doing it has the usual consequence. Fake Chaster, no network."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import pytest

from kinks.catalogue import CATALOGUE
from obedience.service import HIS_WORD, IN_CHASTER, get_obedience_today, set_task_photos, task_photos_on, without_photo
from tests.obedience.test_obedience import MORNING, U, World, _all_texts


class NoPhotos(World):
    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path)
        assign, self.asked_photo = self.chaster.assign, []
        self.chaster.assign = lambda lock, text, *, photo=True: (self.asked_photo.append(photo), assign(lock, text))[1]
        set_task_photos(self.core, U, False, MORNING)
        self.tasks.photos = lambda: task_photos_on(self.core, U)
        self.tasks.tick(MORNING)
        self.start()

    def card(self):
        with self.core.transaction() as tx:
            return tx.fetch_one("SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'obedience:task:%'")

    def later(self, minutes: int) -> datetime:
        return self.due() + timedelta(minutes=minutes)

    def state(self) -> str:
        return get_obedience_today(self.core, U, MORNING.date().isoformat())[0]["state"]


def test_no_task_text_keeps_its_photo() -> None:
    for text in [t.text for t in CATALOGUE] + [t.text for t in _all_texts()]:
        bare = without_photo(text)
        assert not re.search(r"\bphotos?\b", bare, re.I) and len(bare) > 8, text
    assert without_photo('Write 20 times: "I obey." Photo: the page.') == 'Write 20 times: "I obey."'
    assert without_photo("The plug in. Photo of the base only. Then keep it in 30 minutes.") == "The plug in. Then keep it in 30 minutes."


def test_the_card_asks_for_no_photo_and_done_counts(tmp_path) -> None:
    w = NoPhotos(tmp_path)
    card = w.card()
    assert w.asked_photo == [False] and "No photo: I take your word for it." in card["text"] and "Photo with" not in card["text"]
    assert [a["label"] for a in json.loads(card["actions_json"])][0] == "Done" and w.state().startswith(IN_CHASTER + "not done yet. No photo is needed")
    assert w.tasks.open_task()["id"] == w.row()["id"]
    assert w.tasks.press(user_id=U, row_id=w.row()["id"], action="done", now=w.later(20)).startswith("Good. Your task counts as done.")
    row = w.row()
    assert (row["status"], row["outcome"], row["review_status"]) == ("passed", "verified", HIS_WORD) and w.chaster.unassigned == 1 and w.failures == []
    assert w.tasks.open_task() is None and w.state() == "done (on his word; no photo was needed)"
    with w.core.transaction() as tx:
        event = json.loads(tx.fetch_one("SELECT payload_json FROM domain_events WHERE event_type = 'obedience.task_decided'")["payload_json"])
    assert event["his_word"] is True                                      # Honesty needs proof, so this one does not raise it
    assert w.tasks.press(user_id=U, row_id=row["id"], action="done", now=w.later(21)) == "That task is already decided."


@pytest.mark.parametrize("entry", [{"status": "completed"}, {"status": "pending_verification", "peerVerification": {"status": "ongoing"}},
                                   {"status": "rejected", "peerVerification": {"status": "rejected"}}])
def test_marked_as_done_in_chaster(tmp_path, entry) -> None:
    """Also with a photo they had sent before the switch: no vote decides about them any more."""
    w = NoPhotos(tmp_path)
    w.chaster.entries[w.row()["task_id"]] = {**entry, "createdAt": w.later(10).isoformat()}
    w.tasks.tick(w.later(12))
    assert (w.row()["status"], w.row()["review_status"]) == ("passed", HIS_WORD)
    with w.core.transaction() as tx:
        assert "counts as done" in tx.fetch_one("SELECT text FROM notifications WHERE dedupe_key LIKE 'obedience:decided:%'")["text"]


@pytest.mark.parametrize("status, reason", [(None, "missed"), ("abandoned", "abandoned")])
def test_not_done_still_counts(tmp_path, status, reason) -> None:
    w = NoPhotos(tmp_path)
    at = datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00")) + timedelta(minutes=5)
    if status:
        at = w.later(5)
        w.chaster.entries[w.row()["task_id"]] = {"status": status, "createdAt": at.isoformat()}
    w.tasks.tick(at)
    assert w.row()["status"] == "failed" and w.failures == [reason]


def test_after_the_deadline_done_is_too_late(tmp_path) -> None:
    w = NoPhotos(tmp_path)
    late = datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00")) + timedelta(hours=1)
    assert "The deadline has passed" in w.tasks.press(user_id=U, row_id=w.row()["id"], action="done", now=late) and w.row()["status"] == "assigned"


def test_switched_off_while_a_task_is_out(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    sent, w.chaster.current = [], {"id": w.row()["task_id"], "verificationRequired": True}
    w.chaster.assign = lambda lock, text, *, photo=True: sent.append((text, photo)) or "t9"
    w.tasks.photos = lambda: False
    w.tasks.tick(w.due() + timedelta(minutes=4))
    assert w.chaster.unassigned == 1 and [p for _t, p in sent] == [False] and "Photo" not in sent[0][0]
    assert (w.row()["status"], w.row()["task_id"]) == ("assigned", "t9") and "Photo" not in w.row()["text"]


def test_with_photos_nothing_changes(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    assert w.tasks.press(user_id=U, row_id=w.row()["id"], action="done", now=w.due()) == "I need the photo in Chaster for that." and task_photos_on(w.core, U)
    w.chaster.entries[w.row()["task_id"]] = {"status": "completed", "createdAt": w.due().isoformat()}
    w.tasks.tick(w.due() + timedelta(minutes=5))
    assert w.row()["status"] == "submitted"                               # as before: only a vote decides


def test_the_owners_command(tmp_path, monkeypatch) -> None:
    import io
    from types import SimpleNamespace
    import tenancy.registry
    from cli.main import _tenant_custom_tasks
    w = World(tmp_path)
    with w.core.transaction() as tx:
        tx.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES ('fox', 'x', 'x')")
        tx.execute("INSERT INTO user_channel_identities (id, user_account_id, channel, external_id, created_at) VALUES ('i', 'fox', 'chaster', 'c1', 'x')")
    tenant = SimpleNamespace(id="tenant_fox", status=SimpleNamespace(value="active"), is_tenant_zero=False, discord_id=None, chaster_account_id="c1", joined_over_chaster=True)
    services = SimpleNamespace(registry=SimpleNamespace(get=lambda _id: tenant), tenant_dir=tmp_path)
    monkeypatch.setattr(tenancy.registry, "resolve_db_path", lambda t, d: w.core.db_path)
    for flags, state in (({"off": True}, False), ({}, False), ({"on": True}, True)):
        args = SimpleNamespace(**({"tenant_id": "tenant_fox", "tenant_command": "task-photos", "on": False, "off": False, "status": False} | flags))
        assert _tenant_custom_tasks(args, services, out := io.StringIO(), lambda: MORNING) == 0
        assert task_photos_on(w.core, "fox") is state and f"tenant_fox: {'on' if state else 'off'}." in out.getvalue()


class TestDoneInTime:
    """D203 (live, 2026-12-14): "done" said before the deadline, read late (the bot was off), and the yes to "is it done?" came after it failed."""

    def _missed(self, tmp_path):
        w = NoPhotos(tmp_path)
        deadline = datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00"))
        w.tasks.tick(deadline + timedelta(minutes=5))
        assert w.row()["status"] == "failed" and w.row()["outcome"] == "missed"
        ident = w.row()["id"]
        with w.core.transaction() as tx:
            tx.execute("INSERT INTO infraction_signals (id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, created_at) "
                       "VALUES ('sig', ?, 'obedience_missed', ?, 'tasks', 'Missed.', 'waiting', ?, 'inc', ?)",
                       (U, ident, deadline.isoformat(), deadline.isoformat()))
        return w, deadline

    def test_said_before_the_deadline_it_counts(self, tmp_path) -> None:
        w, deadline = self._missed(tmp_path)
        said = w.tasks.done_in_time(w.row()["id"][:8], deadline - timedelta(minutes=30), deadline + timedelta(hours=8))
        assert said.startswith("Counted:") and (w.row()["status"], w.row()["outcome"], w.row()["review_status"]) == ("passed", "verified", HIS_WORD)
        with w.core.transaction() as tx:
            row = tx.fetch_one("SELECT status, cleared_reason FROM infraction_signals WHERE id = 'sig'")
            assert (row["status"], row["cleared_reason"]) == ("cleared", "done_in_time")
            assert tx.fetch_one("SELECT 1 FROM notifications WHERE dedupe_key = 'infraction:claude:sig'") is None
        assert w.tasks.done_in_time(w.row()["id"][:8], deadline - timedelta(minutes=30), deadline + timedelta(hours=9)) is None

    def test_said_after_the_deadline_it_stays_missed(self, tmp_path) -> None:
        w, deadline = self._missed(tmp_path)
        assert w.tasks.done_in_time(w.row()["id"][:8], deadline + timedelta(minutes=30), deadline + timedelta(hours=8)) is None
        assert w.row()["status"] == "failed"
