"""MCP tokens for logged-in users: issue with a web token, use on /mcp, list, revoke, isolation."""
from __future__ import annotations

from uuid import uuid4

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app.auth.tokens import hash_token
from app.services.mcp_tokens import issue_mcp_token
from tests.conftest import INITIALIZE, MCP_HEADERS, bearer, eval_token, mcp_session

pytestmark = pytest.mark.anyio


async def web_token(http: httpx2.AsyncClient) -> str:
    """Sign up a fresh user and return their web login token."""
    r = await http.post("/api/auth/signup", json={"email": f"mcp-{uuid4().hex[:12]}@example.com", "password": "correct-horse-1"})
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


async def new_mcp_token(http: httpx2.AsyncClient, web: str) -> dict:
    """POST /api/mcp/token with a web token."""
    r = await http.post("/api/mcp/token", headers=bearer(web))
    assert r.status_code == 201, r.text
    return r.json()


async def mcp_status(http: httpx2.AsyncClient, token: str) -> int:
    """HTTP status of an MCP initialize with this token."""
    r = await http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **bearer(token)})
    return r.status_code


async def test_web_token_gets_working_mcp_token(http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """A logged-in user gets an mcp token (30 days, hash only stored) that works with a real MCP client."""
    issued = await new_mcp_token(http, await web_token(http))
    assert issued["token"].startswith("tg_")
    row = db_conn.execute(
        "select kind, expires_at - created_at as ttl from api_tokens where id = %s", (issued["id"],)
    ).fetchone()
    assert row["kind"] == "mcp" and round(row["ttl"].total_seconds() / 86400) == 30
    stored = db_conn.execute("select count(*) as n from api_tokens where token_hash = %s", (hash_token(issued["token"]),)).fetchone()
    assert stored["n"] == 1
    plain = db_conn.execute("select count(*) as n from api_tokens where token_hash = %s", (issued["token"],)).fetchone()
    assert plain["n"] == 0

    async with mcp_session(http, issued["token"]) as s:
        assert len((await s.list_tools()).tools) == 8


@pytest.mark.parametrize("kind", ["none", "eval", "mcp"])
async def test_only_web_tokens_can_issue(http: httpx2.AsyncClient, kind: str) -> None:
    """Issuing needs a web login token; eval and mcp tokens get 401."""
    headers = {}
    if kind == "eval":
        headers = bearer(await eval_token(http))
    elif kind == "mcp":
        headers = bearer((await new_mcp_token(http, await web_token(http)))["token"])
    r = await http.post("/api/mcp/token", headers=headers)
    assert r.status_code == 401 and r.json()["error"]["code"] == "UNAUTHORIZED"


async def test_list_never_shows_tokens_and_revoked_token_gets_401(http: httpx2.AsyncClient) -> None:
    """The list has metadata only; a revoked token stops working on /mcp at once."""
    web = await web_token(http)
    first, second = await new_mcp_token(http, web), await new_mcp_token(http, web)

    r = await http.get("/api/mcp/tokens", headers=bearer(web))
    assert r.status_code == 200
    listed = r.json()
    assert {t["id"] for t in listed} == {first["id"], second["id"]}  # same created_at inside one transaction
    assert all(set(t) == {"id", "created_at", "expires_at", "revoked", "active"} for t in listed)
    assert first["token"] not in r.text and second["token"] not in r.text

    assert await mcp_status(http, first["token"]) == 200
    r = await http.delete(f"/api/mcp/tokens/{first['id']}", headers=bearer(web))
    assert r.status_code == 204
    revoked = await http.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **bearer(first["token"])})
    assert revoked.status_code == 401 and revoked.headers["www-authenticate"] == "Bearer"
    assert await mcp_status(http, second["token"]) == 200  # only that one

    states = {t["id"]: (t["revoked"], t["active"]) for t in (await http.get("/api/mcp/tokens", headers=bearer(web))).json()}
    assert states == {first["id"]: (True, False), second["id"]: (False, True)}
    assert (await http.delete(f"/api/mcp/tokens/{first['id']}", headers=bearer(web))).status_code == 204  # idempotent


async def test_user_a_cannot_revoke_or_list_user_b_tokens(http: httpx2.AsyncClient) -> None:
    """B's token id is NOT_FOUND for A, stays working, and never shows in A's list."""
    web_a, web_b = await web_token(http), await web_token(http)
    b_token = await new_mcp_token(http, web_b)

    r = await http.delete(f"/api/mcp/tokens/{b_token['id']}", headers=bearer(web_a))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    assert (await http.get("/api/mcp/tokens", headers=bearer(web_a))).json() == []
    assert await mcp_status(http, b_token["token"]) == 200
    assert (await http.delete("/api/mcp/tokens/not-a-uuid", headers=bearer(web_a))).status_code == 404


async def test_service_helper_issues_mcp_token(http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """issue_mcp_token (for Genie, server-side) honours the ttl and yields a token /mcp accepts."""
    web = await web_token(http)
    user_id = db_conn.execute(
        "select user_id from api_tokens where token_hash = %s", (hash_token(web),)
    ).fetchone()["user_id"]
    issued = issue_mcp_token(db_conn, user_id, ttl_hours=1)
    # created_at is the DB's transaction time (the test's transaction began earlier), so allow slack.
    assert abs((issued.expires_at - issued.created_at).total_seconds() - 3600) < 300
    assert await mcp_status(http, issued.token) == 200
