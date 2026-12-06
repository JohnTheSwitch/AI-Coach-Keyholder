"""Live, 2026-12-06: GET /conversations answered 403 all day while the Chaster app showed the messages, and the log said only the status.
A refusal now carries Chaster's own short reason, or says the answer was an HTML page (a proxy or bot check, not the API)."""

from __future__ import annotations

import pytest

from chaster import conversation_client
from chaster.conversation_client import ChasterConversationClient, _why
from chaster.lock_client import ChasterLockApiError


class Response:
    def __init__(self, status, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


@pytest.mark.parametrize("response, expected", [
    (Response(403, {"statusCode": 403, "message": "Forbidden resource", "error": "Forbidden"}), ": Forbidden resource"),
    (Response(400, {"message": ["status must be one of", "limit too big"]}), ": status must be one of; limit too big"),
    (Response(403, None, "<!DOCTYPE html><html><title>Attention Required</title>"), " (an HTML page, not the API: a proxy or bot check)"),
    (Response(500, None, "oops"), ""),
    (Response(403, {"error": "Forbidden"}), ""),
])
def test_the_reason(response, expected) -> None:
    assert _why(response) == expected


def test_it_reaches_the_error_and_never_the_token(monkeypatch) -> None:
    monkeypatch.setattr(conversation_client, "send_with_ordered_headers",
                        lambda *a, **k: Response(403, {"message": "Forbidden resource"}))
    with pytest.raises(ChasterLockApiError) as caught:
        ChasterConversationClient().list_conversations(access_token="secret-token-value", status="pending")
    assert "HTTP 403: Forbidden resource." in str(caught.value) and "secret-token-value" not in str(caught.value)
    assert caught.value.status_code == 403
