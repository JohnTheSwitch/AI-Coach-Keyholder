"""
conversation_engine/cloud_adapter.py

Cloud model providers for OTHER installs (owner, 2026-11-28: "let's say HyperDash wants to install it and doesn't have a pc for a local ai";
the owner's own bot stays on Ollama). `MODEL_PROVIDER` = ollama (default) | anthropic | openai | gemini, with that install's own
`MODEL_API_KEY` and `MODEL_NAME`. The same interface as OllamaConversationModel (generate, generate_structured, generate_with_tools,
check_ready), so every other rule is unchanged: models never change state, a failure is never a verdict, and every exchange goes to
logs/model.log like Ollama's.

Caveats an operator must know (docs/roadmap.md, Ideas): the chats, judge explanations and lock state go to that provider; providers'
usage policies may refuse or forbid explicit content, and a refusal is only a model failure here. The key is a secret: it lives only in
the request header and is never logged.
"""

from __future__ import annotations

import json
import time
from typing import Callable

import requests

from conversation_engine.model_types import LLMGenerationError, ModelGenerationRequest, ModelMessage, ModelMessageRole, ModelTurn
from conversation_engine.models import ToolCallRequest
from conversation_engine.ollama_adapter import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MAX_RESPONSE_BODY_BYTES,
    STRUCTURED_OVERHEAD_CHARACTERS,
    ModelReadiness,
    _read_bounded_response_body,
)
from conversation_engine.tools import ToolDefinition
from infrastructure.decision_log import model_call

__all__ = ["CloudConversationModel", "PROVIDERS", "DEFAULT_MODELS", "build_conversation_model"]

PROVIDERS = ("anthropic", "openai", "gemini")
# Only Anthropic gets a default (a current Claude model); the others must name their model in MODEL_NAME.
DEFAULT_MODELS = {"anthropic": "claude-sonnet-5-5"}
_URLS = {"anthropic": "https://api.anthropic.com/v1/messages", "openai": "https://api.openai.com/v1/chat/completions",
         "gemini": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"}
_READ_TIMEOUT = 90.0


def _tokens_for(characters: int) -> int:
    return max(256, min(8192, characters // 3 + 64))


def _strip_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


class CloudConversationModel:
    def __init__(self, *, provider: str, api_key: str, model_name: str, post: Callable | None = None,
                 read_timeout_seconds: float = _READ_TIMEOUT, max_response_body_bytes: int = DEFAULT_MAX_RESPONSE_BODY_BYTES) -> None:
        if provider not in PROVIDERS:
            raise ValueError(f"MODEL_PROVIDER must be one of ollama, {', '.join(PROVIDERS)}")
        if not api_key:
            raise ValueError(f"MODEL_PROVIDER={provider} needs MODEL_API_KEY")
        if not model_name:
            raise ValueError(f"MODEL_PROVIDER={provider} needs MODEL_NAME (the provider's model id)")
        self._provider, self._key, self._model_name = provider, api_key, model_name
        self._post = post or requests.post
        self._read_timeout = read_timeout_seconds
        self._max_body = max_response_body_bytes

    # ------------------------------------------------------------------ the ConversationModel interface

    def check_ready(self) -> ModelReadiness:
        """No network call: configured means ready; the model watch's probe (a short generate) tells whether it really answers."""
        return ModelReadiness(reachable=True, installed=True, available=(self._model_name,))

    def generate(self, *, request: ModelGenerationRequest) -> str:
        turn = self._exchange(request, tools=(), schema=None)
        if turn.text is None:
            raise LLMGenerationError("cloud_unexpected_tool_call")
        return self._bounded(turn.text, request.max_output_characters)

    def generate_structured(self, *, request: ModelGenerationRequest, schema: dict) -> str:
        turn = self._exchange(request, tools=(), schema=schema)
        if turn.text is None:
            raise LLMGenerationError("cloud_unexpected_tool_call")
        return self._bounded(_strip_fences(turn.text), request.max_output_characters + STRUCTURED_OVERHEAD_CHARACTERS)

    def generate_with_tools(self, *, request: ModelGenerationRequest, tools: tuple[ToolDefinition, ...]) -> ModelTurn:
        turn = self._exchange(request, tools=tools, schema=None)
        if turn.text is not None:
            return ModelTurn(text=self._bounded(turn.text, request.max_output_characters))
        return turn

    # ------------------------------------------------------------------ internals

    @staticmethod
    def _bounded(text: str, max_characters: int) -> str:
        text = (text or "").strip()
        if not text:
            raise LLMGenerationError("cloud_empty_response")
        return text[:max_characters]

    def _exchange(self, request: ModelGenerationRequest, *, tools: tuple[ToolDefinition, ...], schema: dict | None) -> ModelTurn:
        build = {"anthropic": self._anthropic_body, "openai": self._openai_body, "gemini": self._gemini_body}[self._provider]
        url, headers, body = build(request, tools, schema)
        started, answer, error = time.monotonic(), None, None
        try:
            payload = self._send(url, headers, body)
            turn = {"anthropic": self._anthropic_turn, "openai": self._openai_turn, "gemini": self._gemini_turn}[self._provider](payload)
            answer = turn.text if turn.text is not None else [{"tool": c.tool_name, "arguments": dict(c.parameters)} for c in turn.tool_calls]
            return turn
        except LLMGenerationError as exc:
            error = str(exc)
            raise
        finally:
            model_call(model=f"{self._provider}:{self._model_name}", messages=[{"role": m.role.value, "content": m.content}
                                                                            for m in request.messages],
                       tools=[t.name for t in tools], structured=schema is not None, answer=answer, error=error,
                       seconds=round(time.monotonic() - started, 2))

    def _send(self, url: str, headers: dict, body: dict) -> dict:
        try:
            response = self._post(url, headers=headers, json=body, timeout=(DEFAULT_CONNECT_TIMEOUT_SECONDS, self._read_timeout),
                                  stream=True, allow_redirects=False)
        except requests.RequestException:
            raise LLMGenerationError("cloud_unreachable")
        try:
            raw = _read_bounded_response_body(response, max_bytes=self._max_body)
            if response.status_code != 200:
                raise LLMGenerationError(f"cloud_http_{response.status_code}")
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise LLMGenerationError("cloud_invalid_json")
        finally:
            response.close()

    @staticmethod
    def _system(request: ModelGenerationRequest, schema: dict | None) -> str:
        parts = [m.content for m in request.messages if m.role is ModelMessageRole.SYSTEM]
        if schema is not None:
            parts.append("Answer with one JSON object only, no other text, matching this JSON schema: " + json.dumps(schema))
        return "\n\n".join(p for p in parts if p)

    # Anthropic Messages API
    def _anthropic_body(self, request, tools, schema):
        messages, n = [], 0
        pending: list[str] = []
        for m in request.messages:
            if m.role is ModelMessageRole.SYSTEM:
                continue
            if m.role is ModelMessageRole.ASSISTANT and m.tool_calls:
                blocks = ([{"type": "text", "text": m.content}] if m.content.strip() else [])
                for call in m.tool_calls:
                    n += 1
                    pending.append(f"toolu_{n:04d}")
                    blocks.append({"type": "tool_use", "id": pending[-1], "name": call.tool_name, "input": dict(call.parameters)})
                messages.append({"role": "assistant", "content": blocks})
            elif m.role is ModelMessageRole.TOOL:
                use_id = pending.pop(0) if pending else f"toolu_{n:04d}"
                messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": use_id, "content": m.content}]})
            else:
                messages.append({"role": m.role.value, "content": m.content})
        body = {"model": self._model_name, "max_tokens": _tokens_for(request.max_output_characters + (2000 if schema else 0)),
                "messages": messages}
        system = self._system(request, schema)
        if system:
            body["system"] = system
        if request.deterministic:
            body["temperature"] = 0
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": dict(t.parameters_schema)} for t in tools]
        return _URLS["anthropic"], {"x-api-key": self._key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, body

    @staticmethod
    def _anthropic_turn(payload: dict) -> ModelTurn:
        blocks = payload.get("content") if isinstance(payload, dict) else None
        if not isinstance(blocks, list):
            raise LLMGenerationError("cloud_invalid_response_shape")
        calls = tuple(ToolCallRequest(tool_name=b["name"], parameters=b.get("input") or {}) for b in blocks
                      if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("name"), str))
        if calls:
            return ModelTurn(tool_calls=calls)
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        if not text.strip():
            raise LLMGenerationError("cloud_empty_response")
        return ModelTurn(text=text)

    # OpenAI Chat Completions API
    def _openai_body(self, request, tools, schema):
        messages, n, pending = [], 0, []
        system = self._system(request, schema)
        if system:
            messages.append({"role": "system", "content": system})
        for m in request.messages:
            if m.role is ModelMessageRole.SYSTEM:
                continue
            if m.role is ModelMessageRole.ASSISTANT and m.tool_calls:
                calls = []
                for call in m.tool_calls:
                    n += 1
                    pending.append(f"call_{n:04d}")
                    calls.append({"id": pending[-1], "type": "function",
                                  "function": {"name": call.tool_name, "arguments": json.dumps(dict(call.parameters))}})
                messages.append({"role": "assistant", "content": m.content or None, "tool_calls": calls})
            elif m.role is ModelMessageRole.TOOL:
                messages.append({"role": "tool", "tool_call_id": pending.pop(0) if pending else f"call_{n:04d}", "content": m.content})
            else:
                messages.append({"role": m.role.value, "content": m.content})
        body = {"model": self._model_name, "messages": messages,
                "max_completion_tokens": _tokens_for(request.max_output_characters + (2000 if schema else 0))}
        if request.deterministic:
            body["seed"] = 42
        if schema is not None:
            body["response_format"] = {"type": "json_object"}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                               "parameters": dict(t.parameters_schema)}} for t in tools]
        return _URLS["openai"], {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}, body

    @staticmethod
    def _openai_turn(payload: dict) -> ModelTurn:
        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMGenerationError("cloud_invalid_response_shape")
        raw_calls = message.get("tool_calls") or []
        calls = []
        for c in raw_calls:
            try:
                args = c["function"].get("arguments") or "{}"
                calls.append(ToolCallRequest(tool_name=c["function"]["name"], parameters=json.loads(args) if isinstance(args, str) else args))
            except (KeyError, TypeError, json.JSONDecodeError):
                raise LLMGenerationError("cloud_invalid_response_shape")
        if calls:
            return ModelTurn(tool_calls=tuple(calls))
        text = message.get("content")
        if not isinstance(text, str) or not text.strip():
            raise LLMGenerationError("cloud_empty_response")
        return ModelTurn(text=text)

    # Google Gemini generateContent API
    def _gemini_body(self, request, tools, schema):
        contents = []
        for m in request.messages:
            if m.role is ModelMessageRole.SYSTEM:
                continue
            if m.role is ModelMessageRole.ASSISTANT and m.tool_calls:
                contents.append({"role": "model", "parts": [{"functionCall": {"name": c.tool_name, "args": dict(c.parameters)}}
                                                            for c in m.tool_calls]})
            elif m.role is ModelMessageRole.TOOL:
                contents.append({"role": "user", "parts": [{"functionResponse": {"name": m.tool_name or "tool",
                                                                                  "response": {"content": m.content}}}]})
            else:
                contents.append({"role": "model" if m.role is ModelMessageRole.ASSISTANT else "user", "parts": [{"text": m.content}]})
        config = {"maxOutputTokens": _tokens_for(request.max_output_characters + (2000 if schema else 0))}
        if request.deterministic:
            config["temperature"] = 0
        if schema is not None:
            config["responseMimeType"] = "application/json"
        body = {"contents": contents, "generationConfig": config}
        system = self._system(request, schema)
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = [{"functionDeclarations": [{"name": t.name, "description": t.description, "parameters": dict(t.parameters_schema)}
                                                       for t in tools]}]
        return _URLS["gemini"].format(model=self._model_name), {"x-goog-api-key": self._key, "Content-Type": "application/json"}, body

    @staticmethod
    def _gemini_turn(payload: dict) -> ModelTurn:
        try:
            parts = payload["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError, TypeError):
            raise LLMGenerationError("cloud_invalid_response_shape")       # a blocked prompt has no candidates: a model failure, never a verdict
        calls = tuple(ToolCallRequest(tool_name=p["functionCall"]["name"], parameters=p["functionCall"].get("args") or {})
                      for p in parts if isinstance(p, dict) and isinstance(p.get("functionCall"), dict))
        if calls:
            return ModelTurn(tool_calls=calls)
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        if not text.strip():
            raise LLMGenerationError("cloud_empty_response")
        return ModelTurn(text=text)


# Owner, 2026-12-21: while gemma is slow (its CPU part starved), qwen3:14b answers; it fits wholly in 16 GB of VRAM. See ollama_adapter.
SLOW_FALLBACK = {"gemma4:26b": "qwen3:14b"}


def build_conversation_model(config):
    """The install's conversation model: Ollama unless MODEL_PROVIDER names a cloud provider. Raises ValueError on a broken setting, so a
    misconfigured install fails at startup instead of failing every message."""
    from conversation_engine.ollama_adapter import OllamaConversationModel
    provider = (getattr(config, "model_provider", None) or "ollama").strip().lower()
    if provider == "ollama":
        return OllamaConversationModel(host=config.ollama_host, model_name=config.ollama_model,
                                       read_timeout_seconds=config.ollama_read_timeout_seconds, keep_alive=config.ollama_keep_alive,
                                       num_ctx=config.ollama_num_ctx, fallback_model=SLOW_FALLBACK.get(config.ollama_model))
    return CloudConversationModel(provider=provider, api_key=getattr(config, "model_api_key", None) or "",
                                  model_name=getattr(config, "model_name", None) or DEFAULT_MODELS.get(provider, ""))
