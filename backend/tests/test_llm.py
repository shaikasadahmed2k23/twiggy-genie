"""LLM providers against mocked HTTP (no real API calls): request shape, streaming parse, fallback."""
from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest

from app.agent.llm import (
    GEMINI_DUMMY_SIGNATURE,
    Done,
    FallbackLLM,
    GeminiLLM,
    GroqLLM,
    LLMError,
    LLMRequest,
    Msg,
    TextDelta,
    ToolCall,
    ToolSpec,
    Usage,
    estimate_cost_usd,
    gemini_schema,
    json_schema_for_tools,
    retry_after_seconds,
)
from app.mcp_server.schemas import NoInput, SearchParams

pytestmark = pytest.mark.anyio

TOOLS = [
    ToolSpec("search_restaurants", "Find food", SearchParams.model_json_schema()),
    ToolSpec("view_cart", "Show cart", NoInput.model_json_schema()),
]


def sse_body(events: list[dict[str, Any] | str]) -> bytes:
    """A text/event-stream body."""
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events).encode()


def client_for(handler: Any, seen: list[httpx2.Request]) -> Any:
    """A client factory whose requests go to `handler` (and are recorded)."""
    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)
    return lambda: httpx2.AsyncClient(transport=httpx2.MockTransport(record))


async def collect(llm: Any, request: LLMRequest) -> list[Any]:
    """All chunks of one call."""
    return [c async for c in llm.stream(request)]


def test_gemini_schema_is_the_openapi_subset() -> None:
    """Nullable unions, exclusive bounds and defaults are converted; titles and $defs are gone."""
    schema = gemini_schema(json_schema_for_tools(SearchParams.model_json_schema()))
    text = json.dumps(schema)
    assert "anyOf" not in text and "title" not in text and "$" not in text and "additionalProperties" not in text
    assert schema["properties"]["max_price"] == {"type": "integer", "description": schema["properties"]["max_price"]["description"],
                                                 "minimum": 1}
    assert '"default"' not in text and '"maxLength"' not in text  # token savers


def test_tool_schema_for_groq_is_compact_json_schema() -> None:
    """Groq gets plain JSON Schema without nullable unions, defaults, length limits or titles."""
    text = json.dumps(json_schema_for_tools(SearchParams.model_json_schema()))
    assert all(k not in text for k in ('"anyOf"', '"default"', '"maxLength"', '"title"', '"$defs"'))
    assert '"exclude_allergens"' in text and '"description"' in text


def test_gemini_thinking_config_per_model() -> None:
    """2.5 Flash runs with thinking off; Gemini 3 models with a low thinking level."""
    assert GeminiLLM("k", "gemini-2.5-flash").body(LLMRequest("S", [], TOOLS))["generationConfig"] == {
        "thinkingConfig": {"thinkingBudget": 0}}
    assert GeminiLLM("k", "gemini-3.8-flash").body(LLMRequest("S", [], TOOLS))["generationConfig"] == {
        "thinkingConfig": {"thinkingLevel": "low"}}


async def test_gemini_request_and_streamed_tool_call() -> None:
    """Gemini: system prompt as systemInstruction, tools declared, text streamed, tool call with
    its thought signature, usage including thinking tokens; the key goes only in a header."""
    seen: list[httpx2.Request] = []
    body = sse_body([
        {"candidates": [{"content": {"role": "model", "parts": [{"text": "Looking "}]}}]},
        {"candidates": [{"content": {"role": "model", "parts": [
            {"text": "now."},
            {"functionCall": {"name": "search_restaurants", "args": {"query": "biryani"}}, "thoughtSignature": "sig1"},
        ]}, "finishReason": "STOP"}],
         "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 30}},
    ])
    llm = GeminiLLM("k-secret", "gemini-3.8-flash", client_for(lambda r: httpx2.Response(200, content=body), seen))
    history = [
        Msg("user", text="hi"),
        Msg("assistant", tool_calls=[ToolCall("c1", "view_cart", {})]),  # from the fallback model: no signature
        Msg("tool", tool_call_id="c1", name="view_cart", result={"items": []}),
    ]
    chunks = await collect(llm, LLMRequest("SYSTEM", history, TOOLS))
    assert [c.text for c in chunks if isinstance(c, TextDelta)] == ["Looking ", "now."]
    done = chunks[-1]
    assert isinstance(done, Done) and done.text == "Looking now."
    assert done.tool_calls[0].name == "search_restaurants" and done.tool_calls[0].args == {"query": "biryani"}
    assert done.tool_calls[0].signature == "sig1"
    assert (done.usage.tokens_in, done.usage.tokens_out) == (100, 50)
    request = seen[0]
    assert "k-secret" not in str(request.url) and request.headers["x-goog-api-key"] == "k-secret"
    assert str(request.url).endswith("/models/gemini-3.8-flash:streamGenerateContent?alt=sse")
    sent = json.loads(request.content)
    assert sent["systemInstruction"]["parts"][0]["text"] == "SYSTEM"
    decls = {d["name"]: d for d in sent["tools"][0]["functionDeclarations"]}
    assert "parameters" in decls["search_restaurants"] and "parameters" not in decls["view_cart"]
    assert sent["contents"][1]["parts"][0]["thoughtSignature"] == GEMINI_DUMMY_SIGNATURE
    assert sent["contents"][2]["parts"][0]["functionResponse"] == {"name": "view_cart", "response": {"items": []}}
    assert sent["toolConfig"]["functionCallingConfig"]["mode"] == "AUTO"


async def test_groq_assembles_streamed_tool_call_fragments() -> None:
    """Groq: OpenAI-style request; tool call arguments arrive in fragments and are joined."""
    seen: list[httpx2.Request] = []
    body = sse_body([
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t1", "function": {"name": "search_restaurants", "arguments": '{"que'}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'ry": "dosa"}'}}]}}]},
        {"choices": [], "usage": {"prompt_tokens": 70, "completion_tokens": 9}},
        "[DONE]",
    ])
    llm = GroqLLM("g-secret", "openai/gpt-oss-120b", client_for(lambda r: httpx2.Response(200, content=body), seen))
    chunks = await collect(llm, LLMRequest("SYSTEM", [Msg("user", text="dosa")], TOOLS, allow_tools=False))
    done = chunks[-1]
    assert done.tool_calls[0].id == "t1" and done.tool_calls[0].args == {"query": "dosa"}
    assert (done.usage.tokens_in, done.usage.tokens_out) == (70, 9)
    sent = json.loads(seen[0].content)
    assert sent["messages"][0] == {"role": "system", "content": "SYSTEM"}
    assert sent["tool_choice"] == "none" and sent["model"] == "openai/gpt-oss-120b"
    assert seen[0].headers["authorization"] == "Bearer g-secret"


async def test_fallback_on_primary_error_then_sticky() -> None:
    """A Gemini HTTP error switches to Groq, and the turn's later calls stay on Groq."""
    calls = {"gemini": 0, "groq": 0}

    def gemini(_: httpx2.Request) -> httpx2.Response:
        calls["gemini"] += 1
        return httpx2.Response(503, json={"error": "overloaded"})

    def groq(_: httpx2.Request) -> httpx2.Response:
        calls["groq"] += 1
        return httpx2.Response(200, content=sse_body([{"choices": [{"delta": {"content": "Hi"}}]}, "[DONE]"]))

    llm = FallbackLLM([GeminiLLM("k", "gemini-3.8-flash", client_for(gemini, [])),
                       GroqLLM("g", "openai/gpt-oss-120b", client_for(groq, []))])
    request = LLMRequest("S", [Msg("user", text="hi")], TOOLS)
    for _ in range(2):
        done = (await collect(llm, request))[-1]
        assert done.provider == "groq" and done.text == "Hi"
    assert calls == {"gemini": 1, "groq": 2}


async def test_fallback_on_timeout_and_error_when_all_fail() -> None:
    """A primary that does not answer in time falls back; if the last one fails too, LLMError."""
    class Slow:
        provider, model = "gemini", "gemini-3.8-flash"

        async def stream(self, request: LLMRequest):  # noqa: ANN201
            import anyio
            await anyio.sleep(5)
            yield Done("late", [], Usage(), self.provider, self.model)

    class Broken:
        provider, model = "groq", "openai/gpt-oss-120b"

        async def stream(self, request: LLMRequest):  # noqa: ANN201
            raise LLMError("down")
            yield  # pragma: no cover

    with pytest.raises(LLMError):
        await collect(FallbackLLM([Slow(), Broken()], first_chunk_timeout=0.05), LLMRequest("S", [], TOOLS))


def test_cost_estimate_uses_the_price_table() -> None:
    """Cost = tokens x per-model price; unknown models have no estimate."""
    assert estimate_cost_usd("gemini-3.8-flash", Usage(1_000_000, 100_000)) == pytest.approx(0.75 + 0.375)
    assert estimate_cost_usd("unknown-model", Usage(10, 10)) is None


async def test_429_with_short_wait_is_retried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 429 saying "try again in 0.01s" is retried once on the same provider, after the wait."""
    calls = {"n": 0}

    def groq(_: httpx2.Request) -> httpx2.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx2.Response(429, json={"error": {"message": "Rate limit reached. Please try again in 0.01s.",
                                                        "type": "tokens", "code": "rate_limit_exceeded"}})
        return httpx2.Response(200, content=sse_body([{"choices": [{"delta": {"content": "Hi"}}]}, "[DONE]"]))

    llm = FallbackLLM([GroqLLM("g", "openai/gpt-oss-120b", client_for(groq, []))])
    done = (await collect(llm, LLMRequest("S", [Msg("user", text="hi")], TOOLS)))[-1]
    assert done.text == "Hi" and calls["n"] == 2


async def test_429_with_long_wait_fails_cleanly_and_logs_details(caplog: pytest.LogCaptureFixture) -> None:
    """A 429 asking for more than 10 s is not retried; the failure is logged with provider, status
    and the error body, never the key."""
    def gemini(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                                                    "message": "Quota exceeded. Please try again in 42s."}})

    llm = FallbackLLM([GeminiLLM("secret-key-123", "gemini-2.5-flash", client_for(gemini, []))])
    with caplog.at_level("WARNING", logger="app.agent.llm"), pytest.raises(LLMError) as info:
        await collect(llm, LLMRequest("S", [Msg("user", text="hi")], TOOLS))
    assert info.value.status == 429 and info.value.provider == "gemini" and info.value.retry_after == 42
    logged = caplog.text
    assert "provider=gemini" in logged and "status=429" in logged and "RESOURCE_EXHAUSTED" in logged
    assert "secret-key-123" not in logged and "x-goog-api-key" not in logged


def test_retry_after_parsing() -> None:
    """Retry hints from the header, Groq's message and Gemini's RetryInfo."""
    assert retry_after_seconds({"retry-after": "3"}, "") == 3
    assert retry_after_seconds({}, "Please try again in 7.14s.") == pytest.approx(7.14)
    assert retry_after_seconds({}, "try again in 1m2.5s") == pytest.approx(62.5)
    assert retry_after_seconds({}, '"retryDelay": "6s"') == 6
    assert retry_after_seconds({}, "no hint") is None
