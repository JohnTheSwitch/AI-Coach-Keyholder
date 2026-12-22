"""Live, 2026-12-22: the picture model was loaded with a 262144-token context (36 GB) and the PC stood still. No network."""

from __future__ import annotations

from types import SimpleNamespace

from system import sleep_photo_wiring as wiring


def test_the_picture_reader_asks_for_a_small_context(monkeypatch) -> None:
    sent = []
    monkeypatch.setattr(wiring.requests, "post", lambda url, json, **kw: sent.append(json) or SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"message": {"content": "{}"}}))
    monkeypatch.setattr(wiring, "model_paused", lambda: False)
    assert wiring.ollama_reader("http://x", "m")(b"picture") == "{}"
    assert sent[0]["options"]["num_ctx"] == wiring.READ_NUM_CTX == 8192
