"""The MCP endpoint, through the SDK's real Streamable HTTP client against the app.

Requests go over an in-process ASGI transport, and every DB access (auth, tools, the call log)
uses this test's rolled-back connection, so nothing reaches any database permanently.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from psycopg import Connection
from psycopg.rows import DictRow

from app import db
from app.auth.tokens import hash_token, issue_token
from app.mcp_server.server import run_session_manager
from tests.conftest import savepoint_override

pytestmark = pytest.mark.anyio

BASE = "http://testserver"
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio."""
    return "asyncio"


@pytest.fixture
async def http(db_conn: Connection[DictRow], monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx2.AsyncClient]:
    """An HTTP client into the app with a running MCP session manager; REST and MCP share db_conn."""
    from app.main import app

    original_get_conn = db.get_conn
    override = savepoint_override(db_conn)
    monkeypatch.setattr(db, "get_conn", override)  # MCP auth, tools and the call log
    app.dependency_overrides[original_get_conn] = override  # REST routes
    try:
        async with run_session_manager():
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url=BASE) as client:
                yield client
    finally:
        app.dependency_overrides.clear()


async def eval_token(http: httpx2.AsyncClient, **profile: object) -> str:
    """POST /api/eval/token (the contract endpoint) and return the token."""
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
    r = await http.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return str(r.json()["token"])


@asynccontextmanager
async def mcp_session(http: httpx2.AsyncClient, token: str) -> AsyncIterator[ClientSession]:
    """An initialized SDK ClientSession on /mcp, authenticated with `token`."""
    from app.main import app

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE, headers={"Authorization": f"Bearer {token}"}
    ) as client:
        async with streamable_http_client(f"{BASE}/mcp", http_client=client, terminate_on_close=False) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


# ---------- transport and auth ----------


@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
async def test_mcp_path_answers_without_redirect(http: httpx2.AsyncClient, path: str) -> None:
    """Both spellings serve MCP directly: no 307 to follow."""
    token = await eval_token(http)
    r = await http.post(path, json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
                        follow_redirects=False)
    assert r.status_code == 200, r.text
    assert r.json()["result"]["serverInfo"]["name"] == "twiggy-genie"


@pytest.mark.parametrize("auth", [None, "Bearer tg_not-a-real-token", "Basic abc", "Bearer "])
async def test_missing_or_bad_token_is_401(http: httpx2.AsyncClient, auth: str | None) -> None:
    """No valid bearer token: 401, standard error shape, WWW-Authenticate: Bearer."""
    headers = dict(MCP_HEADERS) | ({"Authorization": auth} if auth else {})
    r = await http.post("/mcp", json=INITIALIZE, headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"
    assert r.json()["error"]["code"] == "UNAUTHORIZED"


async def test_web_token_is_not_accepted_on_mcp(http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """/mcp takes mcp and eval tokens only; a web login token is refused."""
    token = await eval_token(http)
    user_id = db_conn.execute(
        "select user_id from api_tokens where token_hash = %s", (hash_token(token),)
    ).fetchone()["user_id"]
    web = issue_token(db_conn, user_id, "web", 1)
    mcp_kind = issue_token(db_conn, user_id, "mcp", 1)
    r = await http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": f"Bearer {web}"})
    assert r.status_code == 401
    r = await http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": f"Bearer {mcp_kind}"})
    assert r.status_code == 200, r.text


async def test_eval_token_works_with_sdk_client(http: httpx2.AsyncClient) -> None:
    """A token from POST /api/eval/token opens a real SDK client session on /mcp."""
    async with mcp_session(http, await eval_token(http)) as s:
        result = await s.list_tools()
    assert result.tools is not None
