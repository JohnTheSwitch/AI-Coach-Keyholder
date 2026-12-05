"""D120 (owner, 2026-12-05): Chaster showed "Your keyholder is inactive ... Unlock now". The keyholder account's last online time is read
through the documented public profile and the owner is told to sign in from day 5. No network."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from chaster.lock_client import ChasterLockApiError
from chaster.profile_client import PROFILE_BY_ID_URL, ChasterProfileClient, days_since_seen
from system.keyholder_activity import INACTIVE_DAYS, WARN_DAYS, KeyholderActivityWatch

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).parent.parent.parent


def resp(body, status=200):
    r = MagicMock(status_code=status)
    r.json.return_value = body
    return r


class TestClient:
    def test_reads_online_and_last_seen_from_the_public_profile(self) -> None:
        with patch("requests.Session.send", return_value=resp({"_id": "kh", "online": False, "lastSeen": 3600})) as send:
            assert ChasterProfileClient().get_presence(access_token="tok", user_id="k/1") == (False, 3600.0)
        p = send.call_args.args[0]
        assert p.method == "GET" and p.url == f"{PROFILE_BY_ID_URL}/k%2F1" and p.headers["Authorization"] == "Bearer tok"

    def test_wrong_types_are_unknown_and_errors_raise_without_the_token(self) -> None:
        with patch("requests.Session.send", return_value=resp({"online": "yes", "lastSeen": True})):
            assert ChasterProfileClient().get_presence(access_token="t", user_id="k") == (None, None)
        with patch("requests.Session.send", return_value=resp({}, 404)):
            with pytest.raises(ChasterLockApiError) as e:
                ChasterProfileClient().get_presence(access_token="tok", user_id="k")
        assert e.value.status_code == 404 and "tok" not in str(e.value)

    def test_last_seen_as_seconds_ago_or_as_a_unix_time(self) -> None:
        assert days_since_seen(True, None, NOW) == 0.0
        assert days_since_seen(False, 6 * 86400, NOW) == 6.0
        assert round(days_since_seen(False, (NOW - timedelta(days=8)).timestamp(), NOW), 3) == 8.0
        assert days_since_seen(False, None, NOW) is None and days_since_seen(None, -5, NOW) is None


class Queue:
    def __init__(self) -> None:
        self.items: dict[str, dict] = {}

    def enqueue(self, **kw) -> bool:
        if kw["dedupe_key"] in self.items:
            return False
        self.items[kw["dedupe_key"]] = kw
        return True


class Tokens:
    def call_with_token(self, user_id, *, now, operation):
        assert user_id == "kh-user"
        return operation("tok")


def watch(presence, *, connection=SimpleNamespace(chaster_account_id="acc-kh", chaster_username="AI_Coach_Keyholder")):
    queue = Queue()
    client = SimpleNamespace(get_presence=lambda *, access_token, user_id: presence["v"])
    w = KeyholderActivityWatch(owner_user_id="owner", keyholder_user_id="kh-user", connections=SimpleNamespace(get=lambda u: connection),
                               tokens=Tokens(), client=client, queue=queue)
    return w, queue


def test_quiet_while_recently_online_then_one_warning_a_day() -> None:
    presence = {"v": (True, None)}
    w, queue = watch(presence)
    assert w.tick(NOW) == 0.0 and queue.items == {}
    presence["v"] = (False, 4.5 * 86400)
    assert w.tick(NOW) == 4.5 and queue.items == {}
    presence["v"] = (False, 5.2 * 86400)
    w.tick(NOW)
    w.tick(NOW + timedelta(hours=3))                                                     # same day: once
    (note,) = queue.items.values()
    assert note["user_id"] == "owner" and "AI_Coach_Keyholder" in note["text"] and "5 days" in note["text"] and not note["immediate"]
    presence["v"] = (False, 7.4 * 86400)
    w.tick(NOW + timedelta(days=1))
    late = queue.items[f"keyholder_activity:{(NOW + timedelta(days=1)).date().isoformat()}"]
    assert "now shows every wearer" in late["text"] and late["immediate"] and WARN_DAYS == 5 and INACTIVE_DAYS == 7


def test_unknown_or_no_connection_says_nothing() -> None:
    w, queue = watch({"v": (False, None)})
    assert w.tick(NOW) is None and queue.items == {}
    w2, queue2 = watch({"v": (False, 9 * 86400)}, connection=None)
    assert w2.tick(NOW) is None and queue2.items == {}


def test_it_never_tries_to_look_online_by_itself() -> None:
    """The documented public profile only: no socket, no first-party auth route."""
    for path in (ROOT / "chaster" / "profile_client.py", ROOT / "system" / "keyholder_activity.py"):
        source = path.read_text(encoding="utf-8")
        assert "/auth/socket" not in source and "wss://" not in source
        imports = [n.names[0].name for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Import)]
        assert "websockets" not in imports and "aiohttp" not in imports
