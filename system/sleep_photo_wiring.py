"""The vision call for the morning Sleep Score screenshot (owner, 2026-12-03). health_data.sleep_photo decides what counts; this only asks the
local Ollama vision model to read the picture. Ollama unloads it soon after (keep_alive), so the chat model keeps the GPU."""

from __future__ import annotations

import base64
from typing import Callable

import requests

from health_data.sleep_photo import READ_PROMPT, READ_SCHEMA

__all__ = ["SLEEP_PHOTO_MODEL", "ollama_reader"]

# Owner, 2026-12-03 ("Yes" to reading it "with the image model you already have"): installed since 2026-10.
SLEEP_PHOTO_MODEL = "qwen3-vl:8b-instruct"
READ_TIMEOUT_SECONDS = 180


def ollama_reader(host: str, model: str) -> Callable[[bytes], str]:
    def read(image: bytes) -> str:
        body = {
            "model": model, "stream": False, "think": False, "keep_alive": "2m", "format": READ_SCHEMA,
            "options": {"temperature": 0, "seed": 42},
            "messages": [{"role": "user", "content": READ_PROMPT, "images": [base64.b64encode(image).decode("ascii")]}],
        }
        response = requests.post(f"{host.rstrip('/')}/api/chat", json=body, timeout=(10, READ_TIMEOUT_SECONDS), allow_redirects=False)
        response.raise_for_status()
        return str(response.json()["message"]["content"])
    return read
