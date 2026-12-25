"""Genie's MCP connection: the official SDK client over Streamable HTTP to our own /mcp.

The bearer token is a short-lived kind=mcp token minted server-side with issue_mcp_token. It lives
only in this process (a small in-memory cache) and is never sent to the browser.
"""
from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import perf_counter
from typing import Any
from uuid import UUID

import anyio
import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from app import db
from app.agent.llm import ToolSpec
from app.config import AGENT_MCP_TOKEN_TTL_HOURS, get_settings
from app.services.mcp_tokens import issue_mcp_token

log = logging.getLogger(__name__)

_TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
_tokens: dict[UUID, tuple[str, datetime]] = {}
_base_url: str | None = None


@dataclass
class ToolOutcome:
    """A tool result as the agent uses it."""

    ok: bool
    data: dict[str, Any]           # structured result, or {"error": {code, message}}
    error_code: str | None = None
    error_message: str | None = None


def _issue(user_id: UUID) -> tuple[str, datetime]:
    """Mint a short-lived mcp token in its own transaction (worker thread)."""
    with db.transaction() as conn:
        issued = issue_mcp_token(conn, user_id, AGENT_MCP_TOKEN_TTL_HOURS)
    assert issued.expires_at is not None
    return issued.token, issued.expires_at


async def agent_token(user_id: UUID) -> str:
    """Genie's mcp token for this user, reused until shortly before it expires."""
    cached = _tokens.get(user_id)
    if cached and cached[1] - _TOKEN_REFRESH_MARGIN > datetime.now(UTC):
        return cached[0]
    token, expires_at = await anyio.to_thread.run_sync(_issue, user_id)
    _tokens[user_id] = (token, expires_at)
    return token


def forget_token(user_id: UUID) -> None:
    """Drop a cached token (e.g. after a 401), so the next turn mints a new one."""
    _tokens.pop(user_id, None)


def _candidate_urls() -> list[str]:
    """Where our own server may be reached from inside the process: loopback on $PORT first
    (what the host runs us on), then BACKEND_URL."""
    urls = []
    port = os.environ.get("PORT")
    if port and port.isdigit():
        urls.append(f"http://127.0.0.1:{port}")
    urls.append(get_settings().backend_url.rstrip("/"))
    return list(dict.fromkeys(urls))


async def mcp_base_url() -> str:
    """The first candidate URL whose /health answers (remembered for the process)."""
    global _base_url
    if _base_url:
        return _base_url
    candidates = _candidate_urls()
    async with httpx2.AsyncClient(timeout=3) as client:
        for url in candidates:
            try:
                if (await client.get(f"{url}/health")).status_code == 200:
                    _base_url = url
                    return url
            except httpx2.HTTPError:
                continue
    log.warning("no MCP base URL answered /health; using %s", candidates[-1])
    return candidates[-1]


async def mcp_http_client(token: str) -> tuple[httpx2.AsyncClient, str]:
    """An HTTP client authenticated with the token, and the /mcp URL (tests swap this function)."""
    base = await mcp_base_url()
    client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=httpx2.Timeout(60, connect=10))
    return client, f"{base}/mcp"


class McpTools:
    """One MCP session for one turn: list the tools, call them."""

    def __init__(self, session: ClientSession, timings: dict[str, int] | None = None) -> None:
        """Wrap an initialized SDK session (timings: how long getting it took, ms, for the turn log)."""
        self._session = session
        self.timings = timings or {}

    async def list_tools(self) -> list[ToolSpec]:
        """The server's tools with their input schemas, as offered to the LLM."""
        result = await self._session.list_tools()
        return [ToolSpec(t.name, t.description or "", dict(t.input_schema)) for t in result.tools]

    async def call(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        """Call a tool; map an isError result to ToolOutcome(ok=False) with our error code."""
        result = await self._session.call_tool(name, args)
        if not isinstance(result, CallToolResult):
            return ToolOutcome(False, {"error": {"code": "INTERNAL_ERROR", "message": "unexpected MCP result"}},
                               "INTERNAL_ERROR", "unexpected MCP result")
        data = result.structured_content
        if data is None:  # e.g. the SDK rejected the arguments before our tool ran
            text = " ".join(getattr(c, "text", "") for c in result.content).strip()
            try:
                parsed = json.loads(text)
                data = parsed if isinstance(parsed, dict) else {"value": parsed}
            except json.JSONDecodeError:
                data = {"error": {"code": "VALIDATION_ERROR", "message": text[:500] or "invalid call"}}
        if result.is_error:
            err = data.get("error") if isinstance(data.get("error"), dict) else {}
            code = str(err.get("code") or "VALIDATION_ERROR")
            message = str(err.get("message") or "tool call failed")
            return ToolOutcome(False, {"error": {"code": code, "message": message}}, code, message)
        return ToolOutcome(True, data)


class _AuthWatch:
    """httpx response hook that notes a 401 from /mcp. The SDK reports any HTTP error as a generic
    "Server returned an error response" and drops the status, so we watch for it ourselves."""

    def __init__(self) -> None:
        """Nothing refused yet."""
        self.unauthorized = False

    async def __call__(self, response: httpx2.Response) -> None:
        """Record a 401."""
        if response.status_code == 401:
            self.unauthorized = True


async def _connect(user_id: UUID, stack: AsyncExitStack, watch: _AuthWatch) -> McpTools:
    """Open and initialize one MCP session on `stack` (closed by the caller)."""
    t0 = perf_counter()
    token = await agent_token(user_id)
    t1 = perf_counter()
    client, url = await mcp_http_client(token)
    hooks = client.event_hooks
    client.event_hooks = {**hooks, "response": [*hooks.get("response", []), watch]}
    await stack.enter_async_context(client)
    read, write = await stack.enter_async_context(
        streamable_http_client(url, http_client=client, terminate_on_close=False)
    )
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    t2 = perf_counter()
    return McpTools(session, {"mcp_token": round((t1 - t0) * 1000), "mcp_connect_init": round((t2 - t1) * 1000)})


@asynccontextmanager
async def open_mcp(user_id: UUID) -> AsyncIterator[McpTools]:
    """An initialized MCP session acting as `user_id`, for the duration of one turn.

    If the cached token is refused (401: revoked, expired early, database restored), it is
    forgotten, a new one is minted and the connection is retried once.
    """
    for attempt in (1, 2):
        stack, watch = AsyncExitStack(), _AuthWatch()
        try:
            tools = await _connect(user_id, stack, watch)
        except Exception:
            await stack.aclose()
            if attempt == 1 and watch.unauthorized:
                log.warning("agent MCP token refused (401); minting a new one and retrying once")
                forget_token(user_id)
                continue
            raise
        break
    async with stack:
        yield tools
