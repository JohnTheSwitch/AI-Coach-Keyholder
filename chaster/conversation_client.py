"""
chaster/conversation_client.py

ChasterConversationClient (v0.39 dual-role, Phase C): the three Chaster chat operations, confirmed against the OpenAPI document
(api.chaster.app/api-json, fetched 2026-10-10). OAuth scope `messaging` for all of them.

- POST /conversations/{conversationId}   body {message}                      -> 201 MessageForPublic   (send)
- GET  /conversations/{conversationId}/messages?limit&lastId                 -> 200 {results[], hasMore} (poll)
- GET  /conversations/by-user/{userId}                                       -> 200 ConversationForPublic (find)
- POST /files/upload   multipart {files[], type="messaging"}                 -> 201 {token}             (D117, spec 0.35.0, 2026-12-05)

D117 (owner, 2026-12-05: "if it needs to send chart and chaster doesn't support that, let it send as a picture"): a picture goes to Chaster's
file storage first; the returned attachment token is the send body's `attachments` (a string, per UpdateConversationDto).

NOT specified by the document (so nothing is assumed): the ordering of `results`, the maximum message length, and what
`lastId` pages over. The poller therefore never relies on ordering. Never logs or raises with the access token.
"""

from __future__ import annotations

from urllib.parse import quote, urlsplit

import requests

from chaster import CHASTER_USER_AGENT
from chaster._http import send_with_ordered_headers
from chaster.lock_client import DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS, ChasterLockApiError

__all__ = ["ChasterConversationClient", "CONVERSATIONS_URL", "FILES_UPLOAD_URL", "MESSAGING_SCOPE", "MAX_POLL_LIMIT", "MAX_PICTURE_BYTES"]

CONVERSATIONS_URL = "https://api.chaster.app/conversations"
MESSAGING_SCOPE = "messaging"
MAX_POLL_LIMIT = 100                       # the documented maximum for `limit`
FILES_UPLOAD_URL = "https://api.chaster.app/files/upload"
MAX_INCOMING_BYTES = 10 * 1024 * 1024      # a picture they send; the same cap as on Discord
MAX_PICTURE_BYTES = 8 * 1024 * 1024        # our own cap: the document gives none, and a drawn card is about 100 kB


def _path_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    return quote(value.strip(), safe="")


def _why(response) -> str:
    """Live, 2026-12-06: GET /conversations answered 403 all day while the app showed the messages; the status alone could not say why.
    Chaster's own short reason (its JSON `message`), or a note that the answer was an HTML page (a proxy, not the API). Never the request,
    so never the token."""
    try:
        body = response.json()
    except ValueError:
        text = (getattr(response, "text", "") or "").lstrip()[:200].lower()
        return " (an HTML page, not the API: a proxy or bot check)" if text.startswith(("<!doctype", "<html")) else ""
    message = body.get("message") if isinstance(body, dict) else None
    if isinstance(message, list):
        message = "; ".join(str(m) for m in message)
    return f": {' '.join(str(message).split())[:150]}" if message else ""


class ChasterConversationClient:
    ledger = None                          # D306: messaging.by_hand.HandWritten, set by the bot: what it sent, and when he wrote himself

    def send_message(self, *, access_token: str, conversation_id: str, message: str, attachments: str | None = None) -> dict:
        """Returns the created MessageForPublic as a raw dict. Raises ChasterLockApiError (a subclass-compatible error that the
        token manager understands: status 401 triggers one refresh) on any failure. `attachments` is a token from `upload_pictures`."""
        self._check_token(access_token)
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be a non-empty string.")
        payload = {"message": message}
        if attachments:
            payload["attachments"] = attachments
        body = self._call("POST", f"{CONVERSATIONS_URL}/{_path_id(conversation_id, 'conversation_id')}",
                          access_token, json=payload, ok=(200, 201))
        if not isinstance(body, dict):
            raise ChasterLockApiError("Chaster's send-message endpoint returned an unexpected response shape.")
        return body

    def upload_pictures(self, *, access_token: str, pictures: tuple[bytes, ...] | list[bytes]) -> str:
        """D117: uploads PNG pictures for a chat message and returns the attachment token. Raises ValueError for no picture or one over
        MAX_PICTURE_BYTES, ChasterLockApiError on any failure or a response without a token."""
        self._check_token(access_token)
        pictures = [p for p in (pictures or ()) if isinstance(p, (bytes, bytearray)) and p]
        if not pictures:
            raise ValueError("pictures must hold at least one non-empty picture.")
        if any(len(p) > MAX_PICTURE_BYTES for p in pictures):
            raise ValueError("A picture is too large to send.")
        files = [("files", (f"picture{i}.png", bytes(p), "image/png")) for i, p in enumerate(pictures, 1)]
        files.append(("type", (None, "messaging")))
        body = self._call("POST", FILES_UPLOAD_URL, access_token, files=files, ok=(200, 201))
        token = body.get("token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise ChasterLockApiError("Chaster's file upload returned no attachment token.")
        return token

    def download_picture(self, *, access_token: str, url: str) -> bytes:
        """D168: one picture from a chat message (AppFileForPublic.url). Only https on Chaster's own hosts is opened, without redirects, and the token goes
        to the API host only. Raises ChasterLockApiError for another host, a refusal, a file over MAX_INCOMING_BYTES or one that is no picture."""
        self._check_token(access_token)
        parts = urlsplit(url if isinstance(url, str) else "")
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or not (host == "chaster.app" or host.endswith(".chaster.app")):
            raise ChasterLockApiError("The picture is not on one of Chaster's own hosts.")
        headers = {"User-Agent": CHASTER_USER_AGENT}
        if host == "api.chaster.app":
            headers["Authorization"] = f"Bearer {access_token}"
        try:
            with requests.get(url, headers=headers, timeout=(DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise ChasterLockApiError(f"Chaster's file host returned HTTP {response.status_code}.", status_code=response.status_code)
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data += chunk
                    if len(data) > MAX_INCOMING_BYTES:
                        raise ChasterLockApiError("The picture is too large to read.")
        except requests.RequestException as exc:
            raise ChasterLockApiError("Network error while opening a picture.") from exc
        if not bytes(data[:12]).startswith((b"\xff\xd8\xff", b"\x89PNG", b"GIF8")) and not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            raise ChasterLockApiError("The file is not a picture this can read.")
        return bytes(data)

    def list_messages(self, *, access_token: str, conversation_id: str, limit: int = 50) -> list[dict]:
        """The newest page Chaster returns (no `lastId`), as raw dicts. Order is NOT assumed."""
        self._check_token(access_token)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_POLL_LIMIT:
            raise ValueError(f"limit must be an int between 1 and {MAX_POLL_LIMIT}.")
        body = self._call("GET", f"{CONVERSATIONS_URL}/{_path_id(conversation_id, 'conversation_id')}/messages",
                          access_token, params={"limit": limit}, ok=(200,))
        results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(results, list):
            raise ChasterLockApiError("Chaster's messages endpoint returned an unexpected response shape.")
        return [item for item in results if isinstance(item, dict)]

    def list_conversations(self, *, access_token: str, status: str = "approved", limit: int = 50) -> list[dict]:
        """Owner, 2026-11-13: the account's conversations, newest first by `lastMessageAt` (`GET /conversations`, params limit 1-100,
        status pending|approved|ignored; GetConversationsRepDto {results, hasMore}). One page only: the inbox watch needs the recent ones."""
        if status not in ("pending", "approved", "ignored"):
            raise ValueError("status must be pending, approved or ignored.")
        body = self._call("GET", CONVERSATIONS_URL, access_token, params={"limit": max(1, min(int(limit), MAX_POLL_LIMIT)), "status": status}, ok=(200,))
        results = body.get("results") if isinstance(body, dict) else None
        return [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []

    def find_conversation_by_user(self, *, access_token: str, chaster_user_id: str) -> dict | None:
        """The existing conversation with that Chaster user, or None when there is none (404)."""
        self._check_token(access_token)
        try:
            body = self._call("GET", f"{CONVERSATIONS_URL}/by-user/{_path_id(chaster_user_id, 'chaster_user_id')}",
                              access_token, ok=(200,))
        except ChasterLockApiError as exc:
            if exc.status_code == 404:
                return None
            raise
        if body is None:
            return None
        if not isinstance(body, dict) or not isinstance(body.get("_id"), str):
            raise ChasterLockApiError("Chaster's conversation lookup returned an unexpected response shape.")
        return body

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _check_token(access_token: str) -> None:
        if not access_token or not access_token.strip():
            raise ValueError("access_token must be a non-empty string.")

    @staticmethod
    def _call(method: str, url: str, access_token: str, *, ok: tuple[int, ...], params: dict | None = None,
              json: object | None = None, files: list | None = None):
        try:
            response = send_with_ordered_headers(
                method, url, params=params, json=json, **({"files": files} if files else {}),
                headers={"Authorization": f"Bearer {access_token}", "User-Agent": CHASTER_USER_AGENT},
                timeout=(DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS),
            )
        except requests.RequestException as exc:
            raise ChasterLockApiError("Network error contacting Chaster's conversations endpoint.") from exc
        if response.status_code not in ok:
            raise ChasterLockApiError(
                f"Chaster's conversations endpoint returned HTTP {response.status_code}{_why(response)}.", status_code=response.status_code)
        try:
            return response.json()
        except ValueError as exc:
            if response.status_code == 204:
                return None
            raise ChasterLockApiError("Chaster's conversations endpoint returned a response this application could not parse.") from exc
