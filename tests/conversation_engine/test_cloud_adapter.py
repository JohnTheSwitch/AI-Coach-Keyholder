"""Cloud model providers for other installs (owner, 2026-11-28). No network: the HTTP post is injected."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from conversation_engine.cloud_adapter import CloudConversationModel, build_conversation_model
from conversation_engine.model_types import LLMGenerationError, ModelGenerationRequest, ModelMessage, ModelMessageRole
from conversation_engine.models import ToolCallRequest
from conversation_engine.ollama_adapter import OllamaConversationModel
from conversation_engine.tools import ToolDefinition


class Response:
    def __init__(self, status, payload):
        self.status_code, self._raw = status, json.dumps(payload).encode()
        self.headers = {"Content-Type": "application/json"}

    def iter_content(self, chunk_size=8192):
        yield self._raw

    def close(self):
        pass


def post_returning(status, payload, seen):
    def post(url, **kw):
        seen.append((url, kw))
        return Response(status, payload)
    return post


def request(*extra, deterministic=False):
    return ModelGenerationRequest(messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content="Be brief."),
                                            ModelMessage(role=ModelMessageRole.USER, content="Hi")) + extra,
                                  max_output_characters=500, deterministic=deterministic)


TOOL = ToolDefinition(name="get_chaster_status", description="Lock status", parameters_schema={"type": "object", "properties": {}, "additionalProperties": False})


def test_anthropic_text_and_tools() -> None:
    seen = []
    m = CloudConversationModel(provider="anthropic", api_key="k", model_name="claude-sonnet-5-5",
                               post=post_returning(200, {"content": [{"type": "text", "text": "Hello."}]}, seen))
    assert m.generate(request=request(deterministic=True)) == "Hello."
    url, kw = seen[0]
    assert url.endswith("/v1/messages") and kw["headers"]["x-api-key"] == "k" and kw["json"]["system"] == "Be brief."
    assert kw["json"]["temperature"] == 0 and kw["json"]["messages"] == [{"role": "user", "content": "Hi"}]
    m2 = CloudConversationModel(provider="anthropic", api_key="k", model_name="x", post=post_returning(
        200, {"content": [{"type": "tool_use", "id": "a", "name": "get_chaster_status", "input": {}}]}, seen))
    turn = m2.generate_with_tools(request=request(), tools=(TOOL,))
    assert turn.tool_calls[0].tool_name == "get_chaster_status" and seen[-1][1]["json"]["tools"][0]["name"] == "get_chaster_status"


def test_openai_structured_and_a_tool_result_round_trip() -> None:
    seen = []
    m = CloudConversationModel(provider="openai", api_key="k", model_name="some-model",
                               post=post_returning(200, {"choices": [{"message": {"content": "```json\n{\"reply\": \"ok\"}\n```"}}]}, seen))
    history = (ModelMessage(role=ModelMessageRole.ASSISTANT, content="", tool_calls=(ToolCallRequest(tool_name="get_chaster_status", parameters={}),)),
               ModelMessage(role=ModelMessageRole.TOOL, content="locked", tool_name="get_chaster_status"))
    assert json.loads(m.generate_structured(request=request(*history), schema={"type": "object"})) == {"reply": "ok"}
    body = seen[0][1]["json"]
    assert body["response_format"] == {"type": "json_object"} and seen[0][1]["headers"]["Authorization"] == "Bearer k"
    assert body["messages"][2]["tool_calls"][0]["id"] == body["messages"][3]["tool_call_id"]


def test_gemini_and_failures_are_model_failures() -> None:
    seen = []
    m = CloudConversationModel(provider="gemini", api_key="k", model_name="g-model",
                               post=post_returning(200, {"candidates": [{"content": {"parts": [{"text": "Hi there."}]}}]}, seen))
    assert m.generate(request=request()) == "Hi there." and "g-model:generateContent" in seen[0][0]
    blocked = CloudConversationModel(provider="gemini", api_key="k", model_name="g", post=post_returning(200, {"promptFeedback": {}}, seen))
    with pytest.raises(LLMGenerationError):
        blocked.generate(request=request())
    refused = CloudConversationModel(provider="openai", api_key="k", model_name="m", post=post_returning(400, {"error": "policy"}, seen))
    with pytest.raises(LLMGenerationError):
        refused.generate(request=request())


def test_the_factory_keeps_ollama_and_refuses_a_broken_setting() -> None:
    base = dict(ollama_host="http://localhost:11434", ollama_model="llama3.1", ollama_read_timeout_seconds=30.0, ollama_keep_alive=None,
                ollama_num_ctx=None)
    assert isinstance(build_conversation_model(SimpleNamespace(**base)), OllamaConversationModel)
    assert isinstance(build_conversation_model(SimpleNamespace(**base, model_provider="anthropic", model_api_key="k", model_name=None)),
                      CloudConversationModel)
    for bad in (dict(model_provider="openai", model_api_key="k", model_name=None), dict(model_provider="anthropic", model_api_key=None),
                dict(model_provider="mystery", model_api_key="k", model_name="m")):
        with pytest.raises(ValueError):
            build_conversation_model(SimpleNamespace(**base, **bad))
