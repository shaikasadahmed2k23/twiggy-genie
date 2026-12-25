"""The LLM interface Genie uses, two providers behind it, and a fallback wrapper.

- `LLM` is the whole interface: `stream(request)` yields TextDelta chunks and ends with one Done
  (tool calls + usage). Tests plug in a scripted fake that implements it.
- GeminiLLM (primary) and GroqLLM (fallback) are raw REST clients with native function calling.
- FallbackLLM tries Gemini and switches to Groq on an error or timeout before Gemini produced
  anything; once switched it stays on Groq for the rest of the turn.

Messages are provider-neutral (`Msg`); each provider converts them and the MCP tool schemas.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import anyio
import httpx2

from app.config import (
    GEMINI_THINKING,
    LLM_PRICES_USD_PER_MTOK,
    LLM_RETRY_MAX_WAIT_SECONDS,
    LLM_TIMEOUT_SECONDS,
    get_settings,
)

log = logging.getLogger(__name__)

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GROQ_BASE = "https://api.groq.com/openai/v1"
# Gemini 3 validates thought signatures on function calls. A call it did not produce itself
# (replayed from an earlier turn, or made by the fallback model) carries this documented placeholder.
GEMINI_DUMMY_SIGNATURE = "skip_thought_signature_validator"


class LLMError(Exception):
    """A provider failed (HTTP error, bad response, timeout). Carries the provider, HTTP status, the
    provider's error body (cut short) and any "retry after" hint; never an API key or headers."""

    def __init__(self, message: str, *, provider: str | None = None, status: int | None = None,
                 body: str | None = None, retry_after: float | None = None) -> None:
        """Store the details used for logging and the 429 retry."""
        super().__init__(message)
        self.provider, self.status, self.body, self.retry_after = provider, status, body, retry_after

    def describe(self) -> str:
        """One log line: provider, status, error body."""
        return f"provider={self.provider} status={self.status} error={self.body or self.args[0]}"


_RETRY_PATTERNS = (
    re.compile(r"try again in\s+(?:(\d+)m)?\s*(\d+(?:\.\d+)?)s", re.I),   # Groq: "Please try again in 7.14s"
    re.compile(r'"retryDelay"\s*:\s*"()(\d+(?:\.\d+)?)s"'),               # Gemini RetryInfo
)


def retry_after_seconds(headers: Any, body: str) -> float | None:
    """The wait a 429 asks for, from the Retry-After header or the error body; None if unknown."""
    value = headers.get("retry-after") if headers is not None else None
    if value:
        try:
            return float(value)
        except ValueError:
            pass
    for pattern in _RETRY_PATTERNS:
        m = pattern.search(body)
        if m:
            return int(m.group(1) or 0) * 60 + float(m.group(2))
    return None


async def error_from_response(provider: str, response: httpx2.Response, secret: str) -> LLMError:
    """An LLMError for a non-200 response: the status and error body, with the key scrubbed."""
    raw = (await response.aread()).decode("utf-8", "replace")
    try:
        parsed = json.loads(raw)
        err = parsed.get("error") if isinstance(parsed, dict) else None
        if isinstance(err, dict):
            summary = " ".join(str(err.get(k)) for k in ("status", "code", "type", "message") if err.get(k))
        else:
            summary = str(err or raw)
    except json.JSONDecodeError:
        summary = raw
    summary = " ".join(summary.split())
    if secret:  # providers don't echo keys, but never let one reach a log
        summary = summary.replace(secret, "***")
    summary = summary[:500]
    return LLMError(f"{provider} HTTP {response.status_code}: {summary}", provider=provider,
                    status=response.status_code, body=summary,
                    retry_after=retry_after_seconds(response.headers, raw) if response.status_code == 429 else None)


@dataclass
class ToolSpec:
    """A tool as offered to the model: name, description, JSON Schema of the arguments."""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass
class ToolCall:
    """A tool call the model asked for. `signature` is Gemini's opaque thought signature."""

    id: str
    name: str
    args: dict[str, Any]
    signature: str | None = None
    parse_error: str | None = None   # the model sent arguments that are not a JSON object


@dataclass
class Msg:
    """One provider-neutral message: user text, an assistant step, or one tool result."""

    role: Literal["user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None            # tool name, for role=tool
    result: dict[str, Any] | None = None  # tool result as the model sees it, for role=tool
    text_signature: str | None = None  # Gemini signature attached to a text part


@dataclass
class Usage:
    """Token usage of one or more LLM calls."""

    tokens_in: int = 0
    tokens_out: int = 0

    def add(self, other: Usage) -> None:
        """Accumulate another call's usage."""
        self.tokens_in += other.tokens_in
        self.tokens_out += other.tokens_out


@dataclass
class LLMRequest:
    """One model call: system prompt, conversation so far, tools, and whether tools may be called."""

    system: str
    messages: list[Msg]
    tools: list[ToolSpec]
    allow_tools: bool = True


@dataclass
class TextDelta:
    """A piece of the reply text, streamed as it arrives."""

    text: str


@dataclass
class Done:
    """End of one model call: the full text, the tool calls, usage, and who answered."""

    text: str
    tool_calls: list[ToolCall]
    usage: Usage
    provider: str
    model: str
    text_signature: str | None = None


Chunk = TextDelta | Done


class LLM(Protocol):
    """What the agent needs from a model."""

    def stream(self, request: LLMRequest) -> AsyncIterator[Chunk]:
        """Stream one model call: TextDelta chunks, then exactly one Done."""
        ...


def estimate_cost_usd(model: str, usage: Usage) -> float | None:
    """Cost of the usage at the model's price (config table); None for an unknown model."""
    price = LLM_PRICES_USD_PER_MTOK.get(model)
    if price is None:
        return None
    return round((usage.tokens_in * price[0] + usage.tokens_out * price[1]) / 1_000_000, 6)


# ---------- schema conversion ----------


def _inline_refs(schema: Any, defs: dict[str, Any]) -> Any:
    """Copy of a JSON Schema with local $refs replaced by their definitions and titles dropped."""
    if isinstance(schema, list):
        return [_inline_refs(s, defs) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        name = str(schema["$ref"]).rsplit("/", 1)[-1]
        merged = {**defs.get(name, {}), **{k: v for k, v in schema.items() if k != "$ref"}}
        return _inline_refs(merged, defs)
    return {k: _inline_refs(v, defs) for k, v in schema.items() if k not in ("$defs", "title")}


_DROP_KEYS = ("default", "minLength", "maxLength", "additionalProperties", "examples")


def _compact(schema: Any) -> Any:
    """Drop keywords that cost tokens but don't help the model pick arguments; anyOf[X, null] -> X
    (every nullable field is optional anyway)."""
    if isinstance(schema, list):
        return [_compact(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    if "anyOf" in schema:
        options = [s for s in schema["anyOf"] if not (isinstance(s, dict) and s.get("type") == "null")]
        if len(options) == 1:
            rest = {k: v for k, v in schema.items() if k != "anyOf"}
            return _compact({**options[0], **rest})
    out = {}
    for k, v in schema.items():
        if k in _DROP_KEYS:
            continue
        out[k] = {n: _compact(p) for n, p in v.items()} if k == "properties" else _compact(v)
    return out


def json_schema_for_tools(schema: dict[str, Any]) -> dict[str, Any]:
    """A compact, self-contained JSON Schema (no $defs/$ref, titles or defaults), always an object."""
    out = _compact(_inline_refs(schema, schema.get("$defs", {})))
    out.setdefault("type", "object")
    out.setdefault("properties", {})
    return out


def gemini_thinking(model: str) -> dict[str, Any] | None:
    """generationConfig.thinkingConfig for a model family (config GEMINI_THINKING), if any."""
    for prefix, config in GEMINI_THINKING.items():
        if model.startswith(prefix):
            return dict(config)
    return None


_GEMINI_KEYS = ("type", "description", "enum", "minimum", "maximum", "minItems", "maxItems", "required")


def gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert a self-contained JSON Schema to Gemini's OpenAPI-subset Schema object:
    anyOf[X, null] becomes X with nullable, exclusive bounds become inclusive, defaults move into
    the description, unsupported keywords are dropped."""
    if "anyOf" in schema:
        options = [s for s in schema["anyOf"] if s.get("type") != "null"]
        nullable = len(options) < len(schema["anyOf"])
        if len(options) == 1:
            base = {**options[0], **{k: v for k, v in schema.items() if k != "anyOf"}}
            out = gemini_schema(base)
        else:
            out = {"anyOf": [gemini_schema(s) for s in options]}
            if "description" in schema:
                out["description"] = schema["description"]
        if nullable:
            out["nullable"] = True
        return out
    out = {k: schema[k] for k in _GEMINI_KEYS if k in schema}
    is_int = schema.get("type") == "integer"
    if "exclusiveMinimum" in schema:
        out["minimum"] = schema["exclusiveMinimum"] + (1 if is_int else 0)
    if "exclusiveMaximum" in schema:
        out["maximum"] = schema["exclusiveMaximum"] - (1 if is_int else 0)
    if "properties" in schema:
        out["properties"] = {k: gemini_schema(v) for k, v in schema["properties"].items()}
    if "items" in schema and isinstance(schema["items"], dict):
        out["items"] = gemini_schema(schema["items"])
    return out


# ---------- SSE helper ----------


async def _sse_data(response: httpx2.Response) -> AsyncIterator[str]:
    """The `data:` payloads of a text/event-stream response (multi-line data joined)."""
    buf: list[str] = []
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            buf.append(line[5:].lstrip())
        elif line.strip() == "" and buf:
            yield "\n".join(buf)
            buf = []
    if buf:
        yield "\n".join(buf)


_shared_clients: dict[int, httpx2.AsyncClient] = {}


class _SharedClient:
    """`async with` yields the process's keep-alive client for the running event loop and does not
    close it: every LLM call reuses warm TLS connections instead of a new handshake per call."""

    async def __aenter__(self) -> httpx2.AsyncClient:
        """The client for this loop (created on first use)."""
        key = id(asyncio.get_running_loop())
        client = _shared_clients.get(key)
        if client is None or client.is_closed:
            client = httpx2.AsyncClient(
                timeout=httpx2.Timeout(LLM_TIMEOUT_SECONDS, connect=10),
                limits=httpx2.Limits(max_keepalive_connections=10, keepalive_expiry=120),
            )
            _shared_clients.clear()  # a client from another (finished) loop can't be reused
            _shared_clients[key] = client
        return client

    async def __aexit__(self, *exc: object) -> None:
        """Keep the client open for the next call."""


def _http_client() -> Any:
    """The shared HTTP client for one provider call, as an async context (tests pass their own)."""
    return _SharedClient()


# ---------- Gemini ----------


class GeminiLLM:
    """Gemini generateContent (streamed over SSE) with native function calling."""

    provider = "gemini"

    def __init__(self, api_key: str, model: str, client_factory: Callable[[], Any] = _http_client) -> None:
        """Store the key (sent only as a header), the model id and the HTTP client factory."""
        self._key = api_key
        self.model = model
        self._client_factory = client_factory

    def body(self, request: LLMRequest) -> dict[str, Any]:
        """The generateContent request body for a provider-neutral request."""
        contents: list[dict[str, Any]] = []
        for m in request.messages:
            if m.role == "user":
                contents.append({"role": "user", "parts": [{"text": m.text}]})
            elif m.role == "assistant":
                parts: list[dict[str, Any]] = []
                if m.text:
                    part: dict[str, Any] = {"text": m.text}
                    if m.text_signature:
                        part["thoughtSignature"] = m.text_signature
                    parts.append(part)
                for i, call in enumerate(m.tool_calls):
                    fc: dict[str, Any] = {"functionCall": {"name": call.name, "args": call.args}}
                    sig = call.signature or (GEMINI_DUMMY_SIGNATURE if i == 0 else None)
                    if sig:
                        fc["thoughtSignature"] = sig
                    parts.append(fc)
                if parts:
                    contents.append({"role": "model", "parts": parts})
            else:
                response = {"name": m.name, "response": m.result or {}}
                part = {"functionResponse": response}
                if contents and contents[-1]["role"] == "user" and "functionResponse" in contents[-1]["parts"][0]:
                    contents[-1]["parts"].append(part)  # parallel calls: all responses in one turn
                else:
                    contents.append({"role": "user", "parts": [part]})
        declarations = []
        for t in request.tools:
            decl: dict[str, Any] = {"name": t.name, "description": t.description}
            params = gemini_schema(json_schema_for_tools(t.input_schema))
            if params.get("properties"):  # Gemini rejects an OBJECT schema with no properties
                decl["parameters"] = params
            declarations.append(decl)
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": contents,
            "tools": [{"functionDeclarations": declarations}],
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO" if request.allow_tools else "NONE"}},
        }
        thinking = gemini_thinking(self.model)
        if thinking:
            body["generationConfig"] = {"thinkingConfig": thinking}
        return body

    async def stream(self, request: LLMRequest) -> AsyncIterator[Chunk]:
        """Stream one call. Raises LLMError on HTTP errors or a response with no usable content."""
        url = f"{GEMINI_BASE}/models/{self.model}:streamGenerateContent?alt=sse"
        text, text_sig, calls, usage, finish = "", None, [], Usage(), None
        async with self._client_factory() as client:
            async with client.stream(
                "POST", url, json=self.body(request), headers={"x-goog-api-key": self._key}
            ) as response:
                if response.status_code != 200:
                    raise await error_from_response(self.provider, response, self._key)
                async for data in _sse_data(response):
                    chunk = json.loads(data)
                    meta = chunk.get("usageMetadata") or {}
                    if meta:
                        usage = Usage(
                            tokens_in=int(meta.get("promptTokenCount", 0)),
                            tokens_out=int(meta.get("candidatesTokenCount", 0)) + int(meta.get("thoughtsTokenCount", 0)),
                        )
                    for cand in chunk.get("candidates", [])[:1]:
                        finish = cand.get("finishReason") or finish
                        for part in (cand.get("content") or {}).get("parts", []):
                            if part.get("thought"):
                                continue
                            if "functionCall" in part:
                                fc = part["functionCall"]
                                args = fc.get("args") or {}
                                calls.append(ToolCall(
                                    id=fc.get("id") or f"call_{len(calls) + 1}", name=fc.get("name", ""),
                                    args=args if isinstance(args, dict) else {},
                                    signature=part.get("thoughtSignature"),
                                    parse_error=None if isinstance(args, dict) else "arguments must be an object",
                                ))
                            elif part.get("text"):
                                text += part["text"]
                                yield TextDelta(part["text"])
                            if "thoughtSignature" in part and "functionCall" not in part:
                                text_sig = part["thoughtSignature"]
        if not text and not calls:
            raise LLMError(f"gemini returned no content (finishReason={finish})", provider=self.provider,
                           body=f"no content, finishReason={finish}")
        yield Done(text, calls, usage, self.provider, self.model, text_sig)


# ---------- Groq (OpenAI-compatible) ----------


class GroqLLM:
    """Groq chat completions (streamed) with OpenAI-style function calling."""

    provider = "groq"

    def __init__(self, api_key: str, model: str, client_factory: Callable[[], Any] = _http_client) -> None:
        """Store the key (sent only as a header), the model id and the HTTP client factory."""
        self._key = api_key
        self.model = model
        self._client_factory = client_factory

    def body(self, request: LLMRequest) -> dict[str, Any]:
        """The chat/completions request body for a provider-neutral request."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": request.system}]
        for m in request.messages:
            if m.role == "user":
                messages.append({"role": "user", "content": m.text})
            elif m.role == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.text or None}
                if m.tool_calls:
                    msg["tool_calls"] = [
                        {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                        for c in m.tool_calls
                    ]
                messages.append(msg)
            else:
                messages.append({
                    "role": "tool", "tool_call_id": m.tool_call_id,
                    "content": json.dumps(m.result or {}, ensure_ascii=False),
                })
        return {
            "model": self.model,
            "messages": messages,
            "tools": [
                {"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": json_schema_for_tools(t.input_schema),
                }}
                for t in request.tools
            ],
            "tool_choice": "auto" if request.allow_tools else "none",
            "stream": True,
            "stream_options": {"include_usage": True},
        }

    async def stream(self, request: LLMRequest) -> AsyncIterator[Chunk]:
        """Stream one call, assembling tool calls from their argument fragments."""
        text, usage = "", Usage()
        partial: dict[int, dict[str, str]] = {}
        async with self._client_factory() as client:
            async with client.stream(
                "POST", f"{GROQ_BASE}/chat/completions", json=self.body(request),
                headers={"Authorization": f"Bearer {self._key}"},
            ) as response:
                if response.status_code != 200:
                    raise await error_from_response(self.provider, response, self._key)
                async for data in _sse_data(response):
                    if data.strip() == "[DONE]":
                        break
                    chunk = json.loads(data)
                    raw_usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
                    if raw_usage:
                        usage = Usage(int(raw_usage.get("prompt_tokens", 0)), int(raw_usage.get("completion_tokens", 0)))
                    for choice in chunk.get("choices", [])[:1]:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            text += delta["content"]
                            yield TextDelta(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            slot = partial.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "arguments": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["arguments"] += fn.get("arguments") or ""
        calls = []
        for i in sorted(partial):
            slot = partial[i]
            try:
                args = json.loads(slot["arguments"] or "{}")
                error = None if isinstance(args, dict) else "arguments must be an object"
            except json.JSONDecodeError:
                args, error = {}, "arguments were not valid JSON"
            calls.append(ToolCall(slot["id"] or f"call_{i + 1}", slot["name"], args if isinstance(args, dict) else {},
                                  parse_error=error))
        if not text and not calls:
            raise LLMError("groq returned no content", provider=self.provider, body="no content")
        yield Done(text, calls, usage, self.provider, self.model)


# ---------- fallback ----------


class FallbackLLM:
    """Primary first; on an error or timeout BEFORE the primary streamed anything, the next one.
    A 429 that asks to wait at most LLM_RETRY_MAX_WAIT_SECONDS is retried once on the same provider
    after that wait. After a switch the fallback stays in use (sticky), so one turn does not flip
    back and forth. Every failure is logged with provider, status and error body."""

    def __init__(self, providers: list[Any], first_chunk_timeout: float = LLM_TIMEOUT_SECONDS,
                 max_retry_wait: float = LLM_RETRY_MAX_WAIT_SECONDS) -> None:
        """providers: GeminiLLM / GroqLLM (or anything with stream(), provider and model), in order."""
        if not providers:
            raise LLMError("no LLM configured: set GEMINI_API_KEY and/or GROQ_API_KEY", body="no provider configured")
        self._providers = providers
        self._timeout = first_chunk_timeout
        self._max_retry_wait = max_retry_wait

    @staticmethod
    def _as_llm_error(provider: Any, exc: Exception) -> LLMError:
        """Any provider failure as an LLMError with details for the log."""
        if isinstance(exc, LLMError):
            exc.provider = exc.provider or provider.provider
            return exc
        if isinstance(exc, TimeoutError):
            return LLMError(f"{provider.provider} timed out", provider=provider.provider,
                            body=f"no response within {LLM_TIMEOUT_SECONDS}s")
        return LLMError(f"{provider.provider} failed: {type(exc).__name__}", provider=provider.provider,
                        body=f"{type(exc).__name__}: {exc}"[:500])

    async def stream(self, request: LLMRequest) -> AsyncIterator[Chunk]:
        """Stream from the first provider that starts answering."""
        retried: set[int] = set()
        while True:
            provider = self._providers[0]
            iterator = provider.stream(request).__aiter__()
            try:
                with anyio.fail_after(self._timeout):
                    first = await iterator.__anext__()
            except (LLMError, httpx2.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
                await iterator.aclose()
                error = self._as_llm_error(provider, exc)
                log.warning("LLM call failed: model=%s %s", getattr(provider, "model", "?"), error.describe())
                wait = error.retry_after
                if error.status == 429 and wait is not None and wait <= self._max_retry_wait and id(provider) not in retried:
                    retried.add(id(provider))
                    log.warning("LLM %s rate-limited; retrying once in %.1fs", provider.provider, wait)
                    await anyio.sleep(wait)
                    continue
                if len(self._providers) == 1:
                    raise error from exc
                log.warning("LLM %s unavailable; falling back to %s", provider.provider, self._providers[1].provider)
                self._providers = self._providers[1:]
                continue
            yield first
            async for chunk in iterator:
                yield chunk
            return


def default_llm() -> LLM:
    """Gemini (primary) then Groq (fallback), whichever keys are configured. One per turn."""
    s = get_settings()
    providers: list[Any] = []
    if s.gemini_api_key and s.gemini_api_key.get_secret_value():
        providers.append(GeminiLLM(s.gemini_api_key.get_secret_value(), s.gemini_model))
    if s.groq_api_key and s.groq_api_key.get_secret_value():
        providers.append(GroqLLM(s.groq_api_key.get_secret_value(), s.groq_model))
    return FallbackLLM(providers)
