"""
chaster/profile_client.py

D120 (owner, 2026-12-05: Chaster showed him "Your keyholder is inactive ... Unlock now"; "We should somehow fix that"). Chaster offers every
wearer an early unlock once their keyholder "has been inactive for more than 7 days" (docs.chaster.app/unlock-your-lock). The bot's API calls
do not count as activity there, so the keyholder account's presence is read through the documented public profile:

- GET /users/profile/by-id/{userId}  -> 200 UserForPublic {online: bool, lastSeen: number | null ("User last seen, in seconds")}

`lastSeen` is not specified further: a value above 1e9 is read as a Unix time in seconds, anything else as seconds ago (7 days is 604,800;
the two can't be confused). Null (the account hides its online status) or a wrong type is unknown, never a guess. Read-only.
"""

from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

import requests

from chaster import CHASTER_USER_AGENT
from chaster._http import send_with_ordered_headers
from chaster.lock_client import DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS, ChasterLockApiError

__all__ = ["ChasterProfileClient", "PROFILE_BY_ID_URL", "days_since_seen"]

PROFILE_BY_ID_URL = "https://api.chaster.app/users/profile/by-id"
USER_PROFILE_URL = "https://api.chaster.app/user-profile"
_EPOCH_FLOOR = 1e9


def days_since_seen(online, last_seen, now: datetime) -> float | None:
    """Days since the account was last online; 0 while online; None when unknown."""
    if online is True:
        return 0.0
    if isinstance(last_seen, bool) or not isinstance(last_seen, (int, float)) or last_seen < 0:
        return None
    if last_seen > _EPOCH_FLOOR:
        return max(0.0, (now - datetime.fromtimestamp(last_seen, tz=timezone.utc)).total_seconds() / 86400)
    return last_seen / 86400


class ChasterProfileClient:
    def get_public_profile(self, *, access_token: str, username: str) -> tuple[dict, dict | None]:
        """D287: (GET /user-profile/{username}/overview, GET .../statistics or None when that part can't be read), as Chaster returns them."""
        overview = self._get(access_token, username, "overview")
        try:
            return overview, self._get(access_token, username, "statistics")
        except ChasterLockApiError as exc:
            if exc.status_code == 401:
                raise                                       # the token manager refreshes the token and asks again
            return overview, None

    @staticmethod
    def _get(access_token: str, username: str, part: str) -> dict:
        if not access_token or not access_token.strip() or not isinstance(username, str) or not username.strip():
            raise ValueError("access_token and username must be non-empty strings.")
        try:
            response = send_with_ordered_headers("GET", f"{USER_PROFILE_URL}/{quote(username.strip(), safe='')}/{part}",
                                                 headers={"Authorization": f"Bearer {access_token}", "User-Agent": CHASTER_USER_AGENT},
                                                 timeout=(DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS))
        except requests.RequestException as exc:
            raise ChasterLockApiError("Network error reading a Chaster profile.") from exc
        if response.status_code != 200:
            raise ChasterLockApiError(f"Chaster's profile endpoint returned HTTP {response.status_code}.", status_code=response.status_code)
        try:
            body = response.json()
        except ValueError as exc:
            raise ChasterLockApiError("Chaster's profile endpoint returned a response this application could not parse.") from exc
        if not isinstance(body, dict):
            raise ChasterLockApiError("Chaster's profile endpoint returned an unexpected response shape.")
        return body

    def get_presence(self, *, access_token: str, user_id: str) -> tuple[bool | None, float | None]:
        """(online, lastSeen) as Chaster reports them, each None when absent or of the wrong type. Raises ChasterLockApiError on failure."""
        if not access_token or not access_token.strip():
            raise ValueError("access_token must be a non-empty string.")
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string.")
        try:
            response = send_with_ordered_headers(
                "GET", f"{PROFILE_BY_ID_URL}/{quote(user_id.strip(), safe='')}",
                headers={"Authorization": f"Bearer {access_token}", "User-Agent": CHASTER_USER_AGENT},
                timeout=(DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS))
        except requests.RequestException as exc:
            raise ChasterLockApiError("Network error reading a Chaster profile.") from exc
        if response.status_code != 200:
            raise ChasterLockApiError(f"Chaster's profile endpoint returned HTTP {response.status_code}.", status_code=response.status_code)
        try:
            body = response.json()
        except ValueError as exc:
            raise ChasterLockApiError("Chaster's profile endpoint returned a response this application could not parse.") from exc
        if not isinstance(body, dict):
            raise ChasterLockApiError("Chaster's profile endpoint returned an unexpected response shape.")
        online = body.get("online") if isinstance(body.get("online"), bool) else None
        seen = body.get("lastSeen")
        seen = float(seen) if isinstance(seen, (int, float)) and not isinstance(seen, bool) else None
        return online, seen
