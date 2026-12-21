"""Owner, 2026-12-21: while gemma is slow (its CPU part starved by a video encode), the smaller model that fits in VRAM answers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from conversation_engine import ollama_adapter
from conversation_engine.cloud_adapter import SLOW_FALLBACK
from conversation_engine.model_types import LLMGenerationError
from conversation_engine.ollama_adapter import OllamaConversationModel


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(ollama_adapter, "model_call", lambda **kw: None)
    monkeypatch.setattr(ollama_adapter, "model_paused", lambda: False)


def _model(answers):
    m = OllamaConversationModel(host="http://x", model_name="big", fallback_model="small")
    used = []

    def once(*, request, tools, response_format=None, model=None):
        used.append(model)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    m._post_chat_once = once
    return m, used


REQ = SimpleNamespace(messages=[])
FAST = {"message": {"content": "hi"}, "prompt_eval_count": 4000, "prompt_eval_duration": 1e9}
SLOW = {"message": {"content": "hi"}, "prompt_eval_count": 4000, "prompt_eval_duration": 60e9}


def test_a_timeout_is_asked_again_of_the_small_model_and_it_stays() -> None:
    m, used = _model([LLMGenerationError("ollama_timeout"), FAST, FAST])
    assert m._post_chat(request=REQ, tools=()) is FAST
    m._post_chat(request=REQ, tools=())
    assert used == ["big", "small", "small"]


def test_a_slow_prompt_read_hands_over_and_it_comes_back_later(monkeypatch) -> None:
    m, used = _model([SLOW, FAST, FAST])
    m._post_chat(request=REQ, tools=())
    m._post_chat(request=REQ, tools=())
    m._slow_until = 0.0                                          # the 20 minutes are over
    m._post_chat(request=REQ, tools=())
    assert used == ["big", "small", "big"]


def test_a_fast_big_model_keeps_answering() -> None:
    m, used = _model([FAST, FAST])
    m._post_chat(request=REQ, tools=())
    m._post_chat(request=REQ, tools=())
    assert used == ["big", "big"]


def test_other_errors_and_no_fallback_are_not_retried() -> None:
    m, used = _model([LLMGenerationError("ollama_http_error")])
    with pytest.raises(LLMGenerationError):
        m._post_chat(request=REQ, tools=())
    m2 = OllamaConversationModel(host="http://x", model_name="gemma4:26b")
    assert m2._current() == "gemma4:26b" and SLOW_FALLBACK["gemma4:26b"] == "qwen3:14b"
