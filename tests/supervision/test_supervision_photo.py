"""Owner, 2026-12-06 ("I think better suited are the photo check-ins"; chose "1 photo a day" and "Yes, both"): in Supervision Mode one photo
check-in a day instead of text check-ins, +0.04 when answered; a DM when supervision starts and when it ends. No network."""

from __future__ import annotations

import json
from datetime import timedelta

from infrastructure.time_format import parse_iso
from supervision.photo_check_ins import PHOTO_SLOT
from tests.supervision.test_checkins import MON, U, local
from tests.supervision.test_photo_check_ins import photo_env, photos


def strict(e, on=True):
    e.svc._is_strict = lambda: on
    return e


def texts(e):
    return [r for r in e.rows() if r["kind"] is None and r["slot_index"] < 90 and r["status"] == "scheduled"]


class TestOnePhotoInsteadOfText:
    def test_supervision_asks_one_photo_a_day_and_no_text(self, tmp_path) -> None:
        e = strict(photo_env(tmp_path, score=0.3))                       # level 1: 3 text check-ins without supervision
        for day in range(3):
            e.svc.tick(local(MON + timedelta(days=day), 6))
        assert texts(e) == [] and [r["local_date"] for r in photos(e)] == [(MON + timedelta(days=d)).isoformat() for d in range(3)]

    def test_without_photo_consent_the_three_text_check_ins_stay(self, tmp_path) -> None:
        e = strict(photo_env(tmp_path, consent=False, score=0.9))
        e.svc.tick(local(MON, 6))
        assert len(texts(e)) == 3 and photos(e) == []

    def test_a_day_drawn_without_one_still_gets_it_when_supervision_starts(self, tmp_path) -> None:
        e = photo_env(tmp_path, score=0.9, fraction=0.99)
        e.svc.tick(local(MON, 6))
        assert photos(e) == []
        e.svc._rand = lambda: 0.0
        strict(e).svc.tick(local(MON, 6, 5))
        [row] = photos(e)
        assert row["slot_index"] == PHOTO_SLOT
        e.svc.tick(local(MON, 6, 10))
        assert len(photos(e)) == 1

    def test_unsent_text_check_ins_are_skipped_never_missed(self, tmp_path) -> None:
        e = photo_env(tmp_path, score=0.3)
        e.svc.tick(local(MON, 6))
        assert len(texts(e)) == 3
        strict(e).svc.tick(local(MON, 6, 5))
        assert texts(e) == [] and "missed" not in e.statuses()

    def test_an_answered_supervision_photo_earns_twice(self, tmp_path) -> None:
        e = strict(photo_env(tmp_path, score=0.9))
        e.svc.tick(local(MON, 6))
        at = parse_iso(photos(e)[0]["due_at"])
        e.svc.tick(at)
        e.pictures.append(at + timedelta(minutes=5))
        e.svc.tick(at + timedelta(minutes=6))
        [event] = e.events("check_in.answered")
        assert json.loads(event["payload_json"])["supervision_photo"] is True

    def test_the_weight(self) -> None:
        from trust_manager.checkin_scoring import checkin_evidence_spec
        assert checkin_evidence_spec("answered_supervision_photo")[1] == 0.04 and checkin_evidence_spec("answered")[1] == 0.02


class TestTheNotices:
    def _run(self, tmp_path, event_type, domain):
        from infrastructure.database import Database
        from tests.supervision.test_checkins import Env
        from system.supervision_notice import supervision_notice_consumers
        core = Env(tmp_path).core
        handler = supervision_notice_consumers(U, "routine")[event_type]
        event = type("E", (), {"id": "ev-1", "event_type": event_type, "payload": {"domain_id": domain}, "occurred_at": local(MON, 9)})()
        with core.transaction() as tx:
            handler(tx, event)
            handler(tx, event)                                              # redelivered: one DM
        with core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind = 'supervision'")]

    def test_start_says_what_changes_and_what_ends_it(self, tmp_path) -> None:
        [text] = self._run(tmp_path, "supervision.entered", "routine")
        assert "started for your routine" in text and "photo check-in a day" in text and "holds your" in text and "verified in Chaster" in text
        assert not any(ch.isdigit() for ch in text)                         # never a score

    def test_end(self, tmp_path) -> None:
        [text] = self._run(tmp_path, "supervision.exited", "hygiene")
        assert "ended for your hygiene openings" in text


class TestTheEstimate:
    def test_photo_mode_counts_one_photo_a_day_at_the_higher_weight(self) -> None:
        from system.release_status import ReleaseStatus
        from tests.supervision.test_checkins import CFG
        seen = []

        def end(domain, now, future, **kw):
            seen.append((len(future), kw))
            return future[3]

        status = ReleaseStatus(user_id=U, holds=lambda: (["supervision_active"], 0), supervision_domains=lambda: ["routine"],
                               supervision_end=end, window_config=CFG, photo_mode=lambda: True)
        text = status._supervision_line(local(MON, 9))
        assert seen == [(14, {"good_weight": 0.04})] and "every photo check-in" in text
