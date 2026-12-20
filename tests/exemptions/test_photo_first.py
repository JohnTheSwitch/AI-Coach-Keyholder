"""D257 (owner, 2026-12-20): with a photo check-in out, a wear exemption waits until its picture is submitted (in the vote is enough);
a health need never waits."""

from __future__ import annotations

from datetime import timedelta

from exemptions.service import PHOTO_FIRST
from tests.exemptions.test_exemptions import NOW, WEARER, World


def test_the_picture_comes_first_but_never_for_health(tmp_path) -> None:
    w = World(tmp_path)
    waiting = {"yes": True}
    w.service.photo_waiting = lambda uid, now: waiting["yes"]
    card = w.service.start(WEARER, NOW)
    assert card.text == PHOTO_FIRST and [a.label for a in card.actions] == ["It's for my health"]
    health = w.service.start(WEARER, NOW, said="I hurt myself and need it off because of pain and swelling")
    assert "health need" in health.text
    waiting["yes"] = False
    assert w.service.start(WEARER, NOW + timedelta(minutes=5)).text != PHOTO_FIRST


def test_no_photo_check_in_means_no_wait(tmp_path) -> None:
    w = World(tmp_path)
    w.service.photo_waiting = lambda uid, now: (_ for _ in ()).throw(RuntimeError("unreadable"))
    assert w.service.start(WEARER, NOW).text != PHOTO_FIRST
