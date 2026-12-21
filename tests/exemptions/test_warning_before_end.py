"""D214 (owner, 2026-12-15: "Add it, but for hygiene I think 10 minutes before is better"): one reminder before an open lock is due back: 10 minutes
before a hygiene opening ends, 15 before an exemption. No network."""

from __future__ import annotations

from datetime import timedelta

from infrastructure.time_format import parse_iso
from tests.exemptions.test_exemption_opening import NOW, World
from tests.exemptions.test_exemptions import WEARER


def soon(w):
    return [r for r in w.notices("exemption_opening") if "minutes left" in r["text"]]


def test_an_exemption_is_warned_fifteen_minutes_before_once(tmp_path) -> None:
    w = World(tmp_path)
    w.approved(hours=6)
    end = parse_iso(w.exemption()["expires_at"])
    w.service.tick(end - timedelta(minutes=20))
    assert soon(w) == []
    w.service.tick(end - timedelta(minutes=15))
    w.service.tick(end - timedelta(minutes=10))
    [notice] = soon(w)
    assert notice["text"].startswith("15 minutes left on your exemption: relock in Chaster by") and "tell me why" in notice["text"]


def test_a_hygiene_opening_is_warned_ten_minutes_before(tmp_path) -> None:
    w = World(tmp_path)
    w.service._allowance = lambda: (3, 30)
    card = w.service.start_hygiene(WEARER, NOW)
    ident = card.actions[0].action_id.split(":")[2]
    w.service.press_hygiene(WEARER, ident, "hopen", NOW)
    w.service.tick(NOW)
    end = parse_iso(w.exemption()["expires_at"])
    w.service.tick(end - timedelta(minutes=14))
    assert soon(w) == []
    w.service.tick(end - timedelta(minutes=10))
    [notice] = soon(w)
    assert notice["text"].startswith("10 minutes left on your hygiene opening") and "tell me why" not in notice["text"]


def test_more_time_warns_again_before_the_new_end(tmp_path) -> None:
    w = World(tmp_path)
    w.approved(hours=6)
    end = parse_iso(w.exemption()["expires_at"])
    w.service.tick(end - timedelta(minutes=10))
    with w.core.transaction() as tx:
        tx.execute("UPDATE wear_exemptions SET expires_at = ?", ((end + timedelta(hours=12)).isoformat().replace("+00:00", "Z"),))
    w.service.tick(end + timedelta(hours=12) - timedelta(minutes=5))
    assert len(soon(w)) == 2


def test_a_lock_relocked_in_chaster_is_not_warned_and_is_settled(tmp_path) -> None:
    """Live, 2026-12-21: relocked in Chaster without pressing I'm back, then "9 minutes left... relock" came half a minute later."""
    from chaster_execution.temporary_opening import OpeningStatus
    w = World(tmp_path)
    w.service._allowance = lambda: (3, 30)
    card = w.service.start_hygiene(WEARER, NOW)
    ident = card.actions[0].action_id.split(":")[2]
    w.service.press_hygiene(WEARER, ident, "hopen", NOW)
    w.service.tick(NOW)
    end = parse_iso(w.exemption()["expires_at"])
    w.opening.state = OpeningStatus(is_open=False, relocked_at=end - timedelta(minutes=11))
    w.service.tick(end - timedelta(minutes=10))
    assert soon(w) == [] and w.exemption()["end_reason"] == "relocked_on_time"
