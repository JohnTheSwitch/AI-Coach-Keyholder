"""The vision call for the morning Sleep Score screenshot (owner, 2026-12-03). health_data.sleep_photo decides what counts; this only asks the
local Ollama vision model to read the picture. Ollama unloads it soon after (keep_alive), so the chat model keeps the GPU."""

from __future__ import annotations

import base64
from typing import Callable

import requests

from conversation_engine.ollama_adapter import model_paused
from health_data.sleep_photo import READ_PROMPT, READ_SCHEMA

__all__ = ["SLEEP_PHOTO_MODEL", "ollama_reader"]

# Owner, 2026-12-03 ("Yes" to reading it "with the image model you already have"): installed since 2026-10.
SLEEP_PHOTO_MODEL = "qwen3-vl:8b-instruct"
READ_TIMEOUT_SECONDS = 180
# Live, 2026-12-22: without it Ollama loaded this model at its full 262144-token context (36 GB), the PC ran out of memory and the bot stood still.
# A phone screenshot is about 2,000 to 4,000 tokens.
READ_NUM_CTX = 8192


def ollama_reader(host: str, model: str, *, prompt: str = READ_PROMPT, schema: dict = READ_SCHEMA) -> Callable[[bytes], str]:
    """Also the Duolingo streak reader (D148) with its own prompt and schema."""
    def read(image: bytes) -> str:
        if model_paused():
            raise RuntimeError("gaming mode: the model is off")           # D248: the reader's own "couldn't read it" applies
        body = {
            "model": model, "stream": False, "think": False, "keep_alive": "2m", "format": schema,
            "options": {"temperature": 0, "seed": 42, "num_ctx": READ_NUM_CTX},
            "messages": [{"role": "user", "content": prompt, "images": [base64.b64encode(image).decode("ascii")]}],
        }
        response = requests.post(f"{host.rstrip('/')}/api/chat", json=body, timeout=(10, READ_TIMEOUT_SECONDS), allow_redirects=False)
        response.raise_for_status()
        return str(response.json()["message"]["content"])
    return read
