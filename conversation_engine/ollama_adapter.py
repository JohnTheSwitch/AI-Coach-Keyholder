"""
conversation_engine/ollama_adapter.py

OllamaConversationModel -- the ONLY file in this project that imports
`requests` for LLM communication. Knows nothing about
ResponseContextSnapshot, ResponsePlan, the recent-history buffer, or
ConversationResponse -- only ModelGenerationRequest -> str
(model_types.py's own ConversationModel Protocol), plus the additive
`generate_with_tools()` (ToolCapableConversationModel) for read-only,
model-initiated tool calls.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass

import requests

from conversation_engine.model_types import (
    LLMGenerationError,
    ModelGenerationRequest,
    ModelMessage,
    ModelTurn,
)
from conversation_engine.models import ToolCallRequest
from infrastructure.decision_log import model_call
from conversation_engine.tools import ToolDefinition

__all__ = [
    "set_model_paused", "model_paused",
    "OllamaConversationModel",
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "DEFAULT_READ_TIMEOUT_SECONDS",
    "DEFAULT_MAX_RESPONSE_BODY_BYTES",
    "DEFAULT_HTTP_CHUNK_SIZE_BYTES",
    "STRUCTURED_OVERHEAD_CHARACTERS",
    "ModelReadiness",
]

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5.0
logger = logging.getLogger("ai_coach_keyholder.conversation_engine")

DEFAULT_READ_TIMEOUT_SECONDS = 30.0
# D184 (owner, 2026-12-11: gemma4:26b): Ollama unloads a model after 5 quiet minutes and loading this one takes about 15 seconds, 40 when something else uses the GPU.
LOADING_READ_TIMEOUT_SECONDS = 120.0
# Owner, 2026-12-21: "the system could see how much free vram there is and from that either load qwen or gemma". Measured that day: VRAM was
# not the limit (Ollama held 14 of 16 GB); gemma4:26b does not fit whole, its rest runs on the CPU, and with the CPU at 100% (a video encode)
# it read a prompt at 63 tokens/s (97 s) where qwen3:14b, wholly on the GPU, read 3,600. So the bot watches gemma's own speed: a timeout, or a
# long prompt read slower than SLOW_PROMPT_TOKENS_PER_SECOND, hands the replies to the smaller model for SLOW_FOR_SECONDS, then gemma is tried
# again. A timed-out message is asked again of the smaller model at once.
SLOW_PROMPT_TOKENS_PER_SECOND = 300.0
SLOW_PROMPT_MIN_TOKENS = 1000
SLOW_FOR_SECONDS = 20 * 60
SLOW_AGAIN_SECONDS = 60 * 60
# D248 (owner, 2026-12-20: gaming mode): while this says so, no request reaches Ollama, so the model is never loaded; the call fails like an
# unreachable model and the callers' own fallbacks apply (a conversation reply waits in the answer-later queue). Set once by the wiring.
_MODEL_PAUSED: list = []


def set_model_paused(paused) -> None:
    """`paused() -> bool`, read before every model call. A failing check never pauses the model."""
    _MODEL_PAUSED[:] = [paused]


def model_paused() -> bool:
    try:
        return bool(_MODEL_PAUSED and _MODEL_PAUSED[0]())
    except Exception:
        return False
# D280: `busy() -> bool`: another program holds much of the graphics card, so the main model would not fit. Set once by the wiring.
_CARD_BUSY: list = []


def set_card_busy(busy) -> None:
    _CARD_BUSY[:] = [busy] if busy is not None else []


def card_busy() -> bool:
    try:
        return bool(_CARD_BUSY and _CARD_BUSY[0]())
    except Exception:
        return False


STAYS_LOADED_SECONDS = 240.0
DEFAULT_MAX_RESPONSE_BODY_BYTES = 1_000_000
STRUCTURED_OVERHEAD_CHARACTERS = 2000   # JSON keys + the two side notes (300 + 500) + escaping
DEFAULT_HTTP_CHUNK_SIZE_BYTES = 8192  # a reasonable default read-chunk size only --
                                       # the actual safety limit is max_bytes itself, not this.


@dataclass(frozen=True, kw_only=True)
class ModelReadiness:
    """What `/api/tags` says about the configured model. `reachable=False` means Ollama did not answer at all."""
    reachable: bool
    installed: bool = False
    available: tuple[str, ...] = ()


def _is_accepted_content_type(content_type: str) -> bool:
    """Accepts 'application/json' and 'application/json; charset=utf-8'
    (case-insensitive on both the media type and the charset value).
    Rejects any other media type, and any explicitly different charset."""
    parts = [p.strip() for p in content_type.split(";")]
    if not parts or parts[0].lower() != "application/json":
        return False
    for param in parts[1:]:
        if "=" not in param:
            continue
        key, _, value = param.partition("=")
        if key.strip().lower() == "charset" and value.strip().lower() != "utf-8":
            return False
    return True


def _read_bounded_response_body(response: requests.Response, *, max_bytes: int) -> bytes:
    """
    Never uses response.content/.text/.json() -- all three would read
    the entire body before any size check could apply. Checks
    Content-Length first (rejecting a declared size over the limit
    before reading anything), but never trusts it -- the actual byte
    count read via iter_content() is checked on every chunk regardless
    of what the header claimed. Exactly max_bytes is accepted;
    max_bytes + 1 is rejected. Transport errors during iteration
    (a slow/partial read failing mid-stream, distinct from the initial
    connect) are mapped to LLMGenerationError here too, not left to
    propagate as a raw requests exception.
    """
    content_length_header = response.headers.get("Content-Length")
    if content_length_header is not None:
        try:
            declared_length = int(content_length_header)
        except ValueError:
            raise LLMGenerationError("ollama_invalid_content_length")
        if declared_length < 0:
            raise LLMGenerationError("ollama_invalid_content_length")
        if declared_length > max_bytes:
            raise LLMGenerationError("ollama_response_too_large")

    body = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=DEFAULT_HTTP_CHUNK_SIZE_BYTES):
            if not chunk:
                continue
            remaining = max_bytes - len(body)
            if len(chunk) > remaining:
                raise LLMGenerationError("ollama_response_too_large")
            body.extend(chunk)
    except requests.RequestException:
        raise LLMGenerationError("ollama_read_error")
    return bytes(body)


class OllamaConversationModel:
    """Talks to Ollama's own `/api/chat` endpoint. `stream=True` on the
    requests.post() call and Ollama's own `"stream": False` payload
    field are two DIFFERENT, unrelated things -- the former lets THIS
    client bound how much of the HTTP body it reads; the latter tells
    OLLAMA to return one complete JSON object instead of an NDJSON
    stream of partial tokens. Both are used, deliberately, together."""

    def __init__(
        self, *, host: str, model_name: str,
        connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
        read_timeout_seconds: float = DEFAULT_READ_TIMEOUT_SECONDS,
        max_response_body_bytes: int = DEFAULT_MAX_RESPONSE_BODY_BYTES,
        keep_alive: str | None = None, num_ctx: int | None = None, fallback_model: str | None = None,
    ) -> None:
        """`keep_alive` (for example "30m") asks Ollama to keep the model loaded between messages, so only the first reply after a quiet
        period pays the load time; None leaves Ollama's own default.

        `num_ctx` sets the context window. Ollama's default follows the model's maximum, which is expensive: on the owner's machine `llama3.1` loaded at
        23 GB and `qwen3-vl` at 46 GB with an 80 second first reply. Every request must send the same value, or Ollama reloads the model."""
        self._host = host.rstrip("/")
        self._model_name = model_name
        self._connect_timeout = connect_timeout_seconds
        self._read_timeout = read_timeout_seconds
        self._max_body_bytes = max_response_body_bytes
        self._keep_alive = keep_alive
        self._num_ctx = num_ctx
        self._answered_at: float | None = None                        # monotonic; None: not since the start
        self._fallback = fallback_model if fallback_model and fallback_model != model_name else None
        self._slow_until: float | None = None                         # monotonic; until then the fallback model answers
        self._loaded: str | None = None                               # the model that answered last
        self._slow_at: float | None = None                            # monotonic; the last time the main model was slow

    def check_ready(self) -> ModelReadiness:
        """Read-only, for diagnostics and a startup warning: is Ollama up, and does it have this model? Never raises."""
        try:
            response = requests.get(f"{self._host}/api/tags", timeout=(self._connect_timeout, self._connect_timeout), stream=True, allow_redirects=False)
        except requests.RequestException:
            return ModelReadiness(reachable=False)
        try:
            if response.status_code != 200:
                return ModelReadiness(reachable=False)
            payload = json.loads(_read_bounded_response_body(response, max_bytes=self._max_body_bytes).decode("utf-8"))
            names = tuple(str(m["name"]) for m in payload["models"])
        except (LLMGenerationError, ValueError, KeyError, TypeError):
            return ModelReadiness(reachable=False)
        finally:
            response.close()
        wanted = {self._model_name, f"{self._model_name}:latest"}
        return ModelReadiness(reachable=True, installed=bool(wanted & set(names)), available=names)

    def generate(self, *, request: ModelGenerationRequest) -> str:
        payload = self._post_chat(request=request, tools=())
        return self._extract_text(payload, max_characters=request.max_output_characters)

    def generate_structured(self, *, request: ModelGenerationRequest, schema: dict) -> str:
        """Asks Ollama for output constrained by a JSON schema (`format`). Returns the RAW text; parsing and validation belong to
        conversation_engine.structured_output. The size bound allows the reply plus the small side fields."""
        payload = self._post_chat(request=request, tools=(), response_format=schema)
        return self._extract_text(payload, max_characters=request.max_output_characters + STRUCTURED_OVERHEAD_CHARACTERS)

    def generate_with_tools(
        self, *, request: ModelGenerationRequest, tools: tuple[ToolDefinition, ...],
    ) -> ModelTurn:
        """Sends Ollama's native `tools` array (when non-empty) and maps
        the reply to a ModelTurn. If the reply contains `tool_calls`,
        any accompanying text is discarded -- the calls win. Otherwise
        the reply is validated exactly like generate()'s. A model that
        does not support tools makes Ollama answer HTTP 400; that is
        reported as `ollama_tools_unsupported` so the engine can fall
        back to the plain path instead of failing every message."""
        payload = self._post_chat(request=request, tools=tools)
        message = payload.get("message") if isinstance(payload, dict) else None
        if not isinstance(message, dict):
            raise LLMGenerationError("ollama_invalid_response_shape")

        raw_calls = message.get("tool_calls")
        if raw_calls:
            if not isinstance(raw_calls, list):
                raise LLMGenerationError("ollama_invalid_response_shape")
            return ModelTurn(tool_calls=tuple(self._parse_tool_call(raw) for raw in raw_calls))
        return ModelTurn(text=self._extract_text(payload, max_characters=request.max_output_characters))

    @staticmethod
    def _parse_tool_call(raw: object) -> ToolCallRequest:
        try:
            function = raw["function"]  # type: ignore[index]
            name = function["name"]
            arguments = function.get("arguments", {})
        except (KeyError, TypeError, AttributeError):
            raise LLMGenerationError("ollama_invalid_response_shape")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError:
                raise LLMGenerationError("ollama_invalid_response_shape")
        if not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
            raise LLMGenerationError("ollama_invalid_response_shape")
        return ToolCallRequest(tool_name=name, parameters=arguments)

    @staticmethod
    def _serialize_message(message: ModelMessage) -> dict:
        serialized: dict = {"role": message.role.value, "content": message.content}
        if message.tool_calls:
            serialized["tool_calls"] = [
                {"function": {"name": call.tool_name, "arguments": dict(call.parameters)}}
                for call in message.tool_calls
            ]
        if message.tool_name is not None:
            serialized["tool_name"] = message.tool_name
        return serialized

    @staticmethod
    def _serialize_tool(tool: ToolDefinition) -> dict:
        return {
            "type": "function",
            "function": {
                "name": tool.name, "description": tool.description,
                "parameters": json.loads(json.dumps(dict(tool.parameters_schema))),
            },
        }

    def _probably_loaded(self) -> bool:
        return (self._answered_at is not None and time.monotonic() - self._answered_at < STAYS_LOADED_SECONDS
                and getattr(self, "_loaded", None) in (None, self._current()))

    def _current(self) -> str:
        """The model that answers now: the fallback while the main one is slow or wouldn't fit on the card (D280), else the main one."""
        fallback, until = getattr(self, "_fallback", None), getattr(self, "_slow_until", None)    # tests build it without __init__
        if fallback is not None and ((until is not None and time.monotonic() < until) or card_busy()):
            return fallback
        return self._model_name

    def _slow(self, why: str) -> None:
        if getattr(self, "_fallback", None) is None:
            return
        # Measured 2026-12-22: a load right after other programs had taken the graphics memory read 58 to 270 tokens/s, and the same model loaded
        # again read 1,800 to 2,900. So the first time it is only loaded afresh; slow again within SLOW_AGAIN_SECONDS, the fallback takes over.
        last, self._slow_at = getattr(self, "_slow_at", None), time.monotonic()
        if last is None or self._slow_at - last > SLOW_AGAIN_SECONDS:
            logger.warning("%s is slow (%s); it is loaded again.", self._model_name, why)
            self._unload()
            return
        if self._current() == self._model_name:
            logger.warning("%s is slow (%s); %s answers for the next %d minutes.", self._model_name, why, self._fallback, SLOW_FOR_SECONDS // 60)
        self._slow_until = time.monotonic() + SLOW_FOR_SECONDS

    def _unload(self) -> None:
        """Best effort: the next request loads the main model again."""
        self._answered_at = None
        try:
            requests.post(f"{self._host}/api/chat", json={"model": self._model_name, "messages": [], "stream": False, "keep_alive": 0},
                          timeout=(self._connect_timeout, 10), allow_redirects=False).close()
        except requests.RequestException as exc:
            logger.info("The slow model could not be unloaded (%s).", type(exc).__name__)

    def _check_speed(self, model: str, payload: object) -> None:
        if model != self._model_name or not isinstance(payload, dict):
            return
        count, duration = payload.get("prompt_eval_count"), payload.get("prompt_eval_duration")
        if isinstance(count, int) and isinstance(duration, (int, float)) and count >= SLOW_PROMPT_MIN_TOKENS and duration > 0:
            rate = count / (duration / 1e9)
            if rate < SLOW_PROMPT_TOKENS_PER_SECOND:
                self._slow(f"read {count} prompt tokens at {rate:.0f}/s")

    def preload(self) -> bool:
        """D184: loads the model without asking it anything, so that it is ready when the message arrives. False when that wasn't needed or didn't work; never raises."""
        if self._probably_loaded():
            return False
        model = self._current()
        body: dict = {"model": model, "messages": [], "stream": False}
        if self._keep_alive:
            body["keep_alive"] = self._keep_alive
        if self._num_ctx:
            body["options"] = {"num_ctx": self._num_ctx}              # the same as every request, or Ollama would load it again
        try:
            response = requests.post(f"{self._host}/api/chat", json=body, timeout=(self._connect_timeout, LOADING_READ_TIMEOUT_SECONDS), stream=True, allow_redirects=False)
        except requests.RequestException as exc:
            logger.info("The model could not be loaded ahead of a message (%s).", type(exc).__name__)
            return False
        try:
            loaded = response.status_code == 200 and bool(_read_bounded_response_body(response, max_bytes=self._max_body_bytes))
        except LLMGenerationError:
            loaded = False
        finally:
            response.close()
        if loaded:
            self._answered_at, self._loaded = time.monotonic(), model
        return loaded

    def _post_chat(self, *, request: ModelGenerationRequest, tools: tuple[ToolDefinition, ...],
                   response_format: dict | None = None) -> dict:
        """Every exchange goes to logs/model.log (owner, 2026-11-10): what the model was given and what it answered, so anyone can see why."""
        if model_paused():
            raise LLMGenerationError("model_paused")                  # D248: gaming mode; nothing is sent, nothing is logged as a model call
        model = self._current()
        try:
            return self._post_chat_logged(model, request=request, tools=tools, response_format=response_format)
        except LLMGenerationError as exc:
            if str(exc) != "ollama_timeout" or model != self._model_name or getattr(self, "_fallback", None) is None:
                raise
            self._slow("a reply timed out")
            return self._post_chat_logged(self._fallback, request=request, tools=tools, response_format=response_format)

    def _post_chat_logged(self, model: str, *, request: ModelGenerationRequest, tools: tuple[ToolDefinition, ...],
                          response_format: dict | None) -> dict:
        started, payload, error = time.monotonic(), None, None
        try:
            payload = self._post_chat_once(request=request, tools=tools, response_format=response_format, model=model)
            self._answered_at, self._loaded = time.monotonic(), model
            self._check_speed(model, payload)
            return payload
        except LLMGenerationError as exc:
            error = str(exc)
            raise
        finally:
            answer = payload.get("message") if isinstance(payload, dict) else None
            model_call(model=model, messages=[self._serialize_message(m) for m in request.messages],
                       tools=[t.name for t in tools], structured=response_format is not None, answer=answer, error=error,
                       seconds=round(time.monotonic() - started, 1))

    def _post_chat_once(self, *, request: ModelGenerationRequest, tools: tuple[ToolDefinition, ...],
                        response_format: dict | None = None, model: str | None = None) -> dict:
        body: dict = {
            "model": model or self._model_name,
            "messages": [self._serialize_message(m) for m in request.messages],
            "stream": False,
            # Owner, 2026-12-03 (qwen3:14b): a thinking model answers without its long hidden reasoning, so replies stay inside the
            # timeouts. Models that cannot think ignore it.
            "think": False,
        }
        if tools:
            body["tools"] = [self._serialize_tool(t) for t in tools]
        if response_format is not None:
            body["format"] = json.loads(json.dumps(response_format))
        if self._keep_alive:
            body["keep_alive"] = self._keep_alive
        if self._num_ctx:
            body["options"] = {"num_ctx": self._num_ctx}
        if getattr(request, "deterministic", False):
            body.setdefault("options", {}).update({"temperature": 0, "seed": 42})
        try:
            response = requests.post(
                f"{self._host}/api/chat",
                json=body,
                timeout=(self._connect_timeout, self._read_timeout if self._probably_loaded() else max(self._read_timeout, LOADING_READ_TIMEOUT_SECONDS)),
                stream=True,
                allow_redirects=False,
            )
        except requests.Timeout:
            self._answered_at = None                                  # perhaps unloaded for another model: the next call waits longer
            raise LLMGenerationError("ollama_timeout")
        except requests.RequestException:
            raise LLMGenerationError("ollama_connection_error")
        # No response object exists yet if requests.post() itself raised above --
        # nothing to close in that case.

        try:
            if response.status_code != 200:
                if tools and response.status_code == 400 and self._reports_tools_unsupported(response):
                    raise LLMGenerationError("ollama_tools_unsupported")
                raise LLMGenerationError("ollama_http_error")

            content_type = response.headers.get("Content-Type", "")
            if not _is_accepted_content_type(content_type):
                raise LLMGenerationError("ollama_invalid_content_type")

            body_bytes = _read_bounded_response_body(response, max_bytes=self._max_body_bytes)

            try:
                decoded = body_bytes.decode("utf-8")
            except UnicodeDecodeError:
                raise LLMGenerationError("ollama_invalid_utf8")

            try:
                return json.loads(decoded)
            except json.JSONDecodeError:
                raise LLMGenerationError("ollama_invalid_json")
        finally:
            response.close()

    @staticmethod
    def _reports_tools_unsupported(response: requests.Response) -> bool:
        """Best-effort, bounded (4 KiB) look at an HTTP 400 body for
        Ollama's "does not support tools" message. Any problem reading
        it means "not recognised" -- the caller then reports an
        ordinary http error."""
        try:
            raw = _read_bounded_response_body(response, max_bytes=4096)
        except Exception:  # noqa: BLE001 -- diagnostic only; any failure means "not recognised"
            return False
        return b"support tools" in raw.lower()

    @staticmethod
    def _extract_text(payload: object, *, max_characters: int) -> str:
        try:
            text = payload["message"]["content"]  # type: ignore[index]
        except (KeyError, TypeError):
            raise LLMGenerationError("ollama_invalid_response_shape")

        if not isinstance(text, str):
            raise LLMGenerationError("ollama_invalid_response_shape")

        # A thinking model that still wrote its reasoning into the answer: only what follows it is the reply.
        if "</think>" in text:
            text = text.rsplit("</think>", 1)[1]
        text = text.strip()
        if not text:
            raise LLMGenerationError("ollama_empty_response")

        if len(text) > max_characters:
            raise LLMGenerationError("ollama_response_too_long")

        return text
