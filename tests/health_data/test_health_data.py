"""Owner, 2026-12-01 ("Could we connect it to apple health?"; Apple Watch; "Workout proof", "Sleep-aware days"; Tailscale)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from health_data.receiver import HealthReceiver, health_host, lan_ipv4, tailscale_ipv4
from health_data.service import HealthData, is_training_proof, parse_hae_date
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
PRAGUE = timezone(timedelta(hours=1))


def _local(dt: datetime) -> date:
    return dt.astimezone(PRAGUE).date()


def _payload(**over):
    workout = {"id": "w1", "name": "Traditional Strength Training", "start": "2026-12-04 17:05:00 +0100", "end": "2026-12-04 18:02:00 +0100",
               "duration": 3420, "source": {"name": "Jirka's Apple Watch", "identifier": "com.apple.health"},
               "heartRate": {"min": {"qty": 70}, "avg": {"qty": 112}, "max": {"qty": 160}}, "activeEnergyBurned": {"qty": 380, "units": "kcal"}}
    workout.update(over)
    return {"data": {"metrics": [{"name": "sleep_analysis", "units": "hr", "data": [
        {"date": "2026-12-04 00:00:00 +0100", "totalSleep": 5.2, "core": 3.0, "deep": 0.8, "rem": 1.4, "awake": 0.3,
         "sleepStart": "2026-12-04 01:40:00 +0100", "sleepEnd": "2026-12-04 07:10:00 +0100", "inBed": 5.6, "source": "Apple Watch"},
        {"date": "broken"}]}, {"name": "step_count", "data": [{"qty": 5000}]}], "workouts": [workout, {"name": "x"}]}}


def test_parsing_keeps_sleep_and_workouts_and_skips_the_broken(core) -> None:  # noqa: F811
    h = HealthData(core, user_id="u", local_date=_local)
    assert h.ingest(_payload(), NOW) == {"nights": 1, "workouts": 1, "skipped": 2}
    assert h.ingest(_payload(), NOW) == {"nights": 1, "workouts": 1, "skipped": 2}            # idempotent
    assert h.get_sleep_hours(date(2026, 12, 4)) == 5.2 and h.short_night(date(2026, 12, 4)) and not h.short_night(date(2026, 12, 3))
    proof = h.get_training_proof("2026-12-04")
    assert proof["duration_min"] == 57.0 and proof["avg_hr"] == 112
    assert h.ingest({"nope": 1}, NOW)["skipped"] == 1
    assert parse_hae_date("2026-12-04 07:10:00 +0100").utcoffset() == timedelta(hours=1) and parse_hae_date("x") is None


@pytest.mark.parametrize("over, counts", [
    ({}, True),
    ({"source": {"name": "Health"}}, False),                         # typed into the Health app: never proof
    ({"heartRate": {"avg": {"qty": 72}}}, False),                    # a watch on the desk
    ({"duration": 900, "end": "2026-12-04 17:20:00 +0100"}, False),  # too short
    ({"name": "Walking"}, False),
])
def test_only_a_real_watch_strength_session_is_proof(core, over, counts) -> None:  # noqa: F811
    h = HealthData(core, user_id="u", local_date=_local)
    h.ingest(_payload(**over), NOW)
    assert (h.get_training_proof("2026-12-04") is not None) is counts


def test_the_receiver_wants_the_token_and_binds_only_to_the_tailnet() -> None:
    from aiohttp.test_utils import TestClient, TestServer
    got = []

    async def store(payload):
        got.append(payload)
        return {"nights": 0, "workouts": 0, "skipped": 0}

    for public in ("8.8.8.8", "0.0.0.0", "100.200.1.1"):                     # never the internet, never every interface
        with pytest.raises(ValueError):
            HealthReceiver(bind_host=public, token="t" * 40, on_payload=store)
    HealthReceiver(bind_host="192.168.1.10", token="t" * 40, on_payload=store)  # owner, 2026-12-05: the home network is allowed
    receiver = HealthReceiver(bind_host="127.0.0.1", token="t" * 40, on_payload=store)

    async def run():
        async with TestClient(TestServer(receiver.build_app())) as client:
            assert (await client.post("/health", json={"data": {}})).status == 401
            assert (await client.post("/health", json={"data": {}}, headers={"Authorization": "Bearer wrong"})).status == 401
            ok = await client.post("/health", json={"data": {}}, headers={"Authorization": "Bearer " + "t" * 40})
            assert ok.status == 200
            assert (await client.post("/health", data="nope", headers={"Authorization": "Bearer " + "t" * 40})).status == 400
    asyncio.run(run())
    assert got == [{"data": {}}]


def test_the_tailscale_address_is_read_only_from_the_tailnet_range() -> None:
    class Out:
        def __init__(self, s):
            self.stdout = s
    assert tailscale_ipv4(run=lambda *a, **k: Out("100.101.5.7\n")) == "100.101.5.7"
    assert tailscale_ipv4(run=lambda *a, **k: Out("192.168.1.4\n")) is None

    def missing(*a, **k):
        raise FileNotFoundError
    assert tailscale_ipv4(run=missing) is None


def test_without_tailscale_the_home_network_address_is_used() -> None:
    """Owner, 2026-12-05: the export from home only, no Tailscale needed."""
    def missing(*a, **k):
        raise FileNotFoundError

    class Out:
        stdout = "100.101.5.7"
    assert health_host(run=missing, probe=lambda: "192.168.1.23") == ("192.168.1.23", "home network")
    assert health_host(run=lambda *a, **k: Out(), probe=lambda: "192.168.1.23") == ("100.101.5.7", "tailnet")   # Tailscale still wins
    assert lan_ipv4(lambda: "10.0.0.5") == "10.0.0.5" and lan_ipv4(lambda: "172.20.1.2") == "172.20.1.2"
    for not_home in ("8.8.8.8", "169.254.3.3", "127.0.0.1", "100.101.5.7", "fe80::1", "junk"):
        assert lan_ipv4(lambda a=not_home: a) is None
    def offline():
        raise OSError("no route")
    assert lan_ipv4(offline) is None and health_host(run=missing, probe=offline) is None


def test_a_watch_workout_passes_the_training_session_and_a_short_night_drops_the_optional_one(tmp_path) -> None:
    from tests.obedience.test_obedience import World
    from tests.training.test_training import plan
    w = World(tmp_path)
    tp = plan(tmp_path / "t")
    import dataclasses
    w.tasks._ports = dataclasses.replace(w.tasks._ports, training=tp.day_task, training_tick=tp.tick)
    fri = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)              # the test helper keeps the old week: legs on Saturday
    w.tasks.tick(fri)
    w.tasks.tick(w.due())
    row = w.row()
    assert row["status"] == "assigned" and row["details"]
    w.tasks.training_proof = lambda d: {"name": "Traditional Strength Training", "duration_min": 55.0, "avg_hr": 110.0,
                                        "end_at": "2026-11-21T11:00:00Z"} if d == row["local_date"] else None
    w.tasks.tick(datetime(2026, 11, 21, 11, 5, tzinfo=timezone.utc))
    assert (w.row()["status"], w.row()["outcome"]) == ("passed", "verified") and w.chaster.unassigned == 1
    tp.short_night = lambda d: d == date(2026, 11, 19)
    assert tp.day_task(date(2026, 11, 19)) is None                       # Thursday's optional session, after a short night


def test_apple_score_entered_by_claude_is_the_nights_score_and_an_export_keeps_it(core) -> None:  # noqa: F811
    """Owner, 2026-12-03: before Tailscale, Claude enters Apple's Sleep Score from his screenshot (sleep-score-record)."""
    from health_data.service import get_sleep_score
    from system.claude_ops_wiring import build_claude_ops
    h = HealthData(core, user_id="u", local_date=_local)
    ops = build_claude_ops(core, owner_user_id="u", health=h)
    handler = ops._handlers["sleep-score-record"] if hasattr(ops, "_handlers") else None
    h.record_apple_score(date(2026, 12, 4), 76, asleep_hours=6.73, sleep_start=datetime(2026, 12, 3, 21, 23, tzinfo=timezone.utc), now=NOW)
    local = lambda dt: dt.astimezone(PRAGUE)  # noqa: E731
    assert get_sleep_score(core, "u", "2026-12-04", local) == 76
    h.ingest(_payload(), NOW)                                                     # the real export arrives later: hours update, score stays
    assert get_sleep_score(core, "u", "2026-12-04", local) == 76 and h.get_sleep_hours(date(2026, 12, 4)) == 5.2
    with pytest.raises(ValueError):
        h.record_apple_score(date(2026, 12, 5), 101, asleep_hours=None, sleep_start=None, now=NOW)
    if handler is not None:
        assert "76" not in handler({"night_date": "2026-12-06", "score": "88", "asleep_hours": "-", "sleep_start": "-"}, "r", NOW)
        assert get_sleep_score(core, "u", "2026-12-06", local) == 88


class TestSleepStages:
    """D111 (owner, 2026-12-05): with Summarize Data off, a nap is never the night and never adds to it."""

    @staticmethod
    def _seg(start, end, value):
        return {"startDate": f"2026-12-{start} +0100", "endDate": f"2026-12-{end} +0100", "value": value, "qty": 0, "source": "Watch"}

    def _post(self, core, segs):  # noqa: F811
        h = HealthData(core, user_id="u", local_date=_local)
        out = h.ingest({"data": {"metrics": [{"name": "sleep_analysis", "data": segs}]}}, datetime(2026, 12, 5, 10, tzinfo=timezone.utc))
        return h, out

    def test_the_night_is_the_longest_session_and_the_nap_is_left_out(self, core) -> None:  # noqa: F811
        segs = [self._seg("03 22:30:00", "04 05:30:00", "Core"),                                      # Thursday night (oldest: dropped)
                self._seg("04 17:14:00", "04 18:10:00", "Core"),                                      # the nap
                self._seg("04 23:40:00", "05 03:00:00", "Core"), self._seg("05 03:00:00", "05 03:15:00", "Awake"),
                self._seg("05 03:15:00", "05 05:00:00", "Deep"), self._seg("05 05:00:00", "05 07:00:00", "REM")]
        h, out = self._post(core, segs)
        assert out["nights"] == 1 and h.get_sleep_hours(date(2026, 12, 5)) == 7.08            # 23:40 -> 07:00 minus 15 min awake
        assert h.get_sleep_hours(date(2026, 12, 4)) is None                                    # the cut-off oldest session is not stored

    def test_an_unknown_shape_is_skipped_and_named(self, core) -> None:  # noqa: F811
        h, out = self._post(core, [{"value": "Core", "from": "x"}])
        assert out == {"nights": 0, "workouts": 0, "skipped": 1}


def test_a_post_that_is_not_json_is_described_by_its_shape_only(caplog) -> None:
    from aiohttp.test_utils import TestClient, TestServer

    async def store(payload):
        return {}
    receiver = HealthReceiver(bind_host="127.0.0.1", token="t" * 40, on_payload=store)

    async def run():
        async with TestClient(TestServer(receiver.build_app())) as client:
            r = await client.post("/health", data="date,sleep\nsecret-value,7", headers={"Authorization": "Bearer " + "t" * 40, "Content-Type": "text/csv"})
            assert r.status == 400
            ok = await client.post("/health", data=b"\xef\xbb\xbf{\"data\": {}}", headers={"Authorization": "Bearer " + "t" * 40})
            assert ok.status == 200                                                   # a byte-order mark is fine
    with caplog.at_level("WARNING", logger="ai_coach_keyholder.health_data"):
        asyncio.run(run())
    text = caplog.text
    assert "text/csv" in text and "text starting with a letter" in text and "secret-value" not in text


def test_a_post_over_the_limit_is_answered_too_large(caplog) -> None:
    """Live, 2026-12-05: every metric unsummarized went over the limit and was answered "not JSON"."""
    from aiohttp.test_utils import TestClient, TestServer
    import health_data.receiver as r

    async def store(payload):
        return {}
    receiver = HealthReceiver(bind_host="127.0.0.1", token="t" * 40, on_payload=store)
    old, r.MAX_BODY = r.MAX_BODY, 1024

    async def run():
        async with TestClient(TestServer(receiver.build_app())) as client:
            resp = await client.post("/health", data="{" + " " * 5000 + "}", headers={"Authorization": "Bearer " + "t" * 40})
            assert resp.status == 413
    try:
        with caplog.at_level("WARNING", logger="ai_coach_keyholder.health_data"):
            asyncio.run(run())
    finally:
        r.MAX_BODY = old
    assert "too large" in caplog.text
