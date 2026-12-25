"""MCP tokens: long-lived bearer tokens a user gives to their own MCP client (or that Genie mints
server-side). Stored only as peppered hashes, like every token; listed without the token."""
from __future__ import annotations

from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.auth.tokens import forget_cached_tokens, hash_token, issue_token
from app.config import MCP_TOKEN_TTL_HOURS
from app.errors import AppError
from app.models import McpTokenInfo, McpTokenIssued


def issue_mcp_token(conn: Connection[DictRow], user_id: UUID, ttl_hours: int = MCP_TOKEN_TTL_HOURS) -> McpTokenIssued:
    """Issue a kind=mcp token for user_id. The plaintext exists only in the return value.

    Also for server-side use by the Genie agent: it must keep the token on the server and never
    send it to the browser.
    """
    token = issue_token(conn, user_id, "mcp", ttl_hours)
    row = conn.execute(
        "select id, created_at, expires_at from api_tokens where token_hash = %s", (hash_token(token),),
    ).fetchone()
    assert row is not None
    return McpTokenIssued(id=row["id"], token=token, created_at=row["created_at"], expires_at=row["expires_at"])


def list_mcp_tokens(conn: Connection[DictRow], user_id: UUID) -> list[McpTokenInfo]:
    """The caller's mcp tokens, newest first. Never includes the token or its hash."""
    rows = conn.execute(
        """
        select id, created_at, expires_at, revoked_at is not null as revoked,
               revoked_at is null and (expires_at is null or expires_at > now()) as active
        from api_tokens where user_id = %s and kind = 'mcp'
        order by created_at desc, id desc
        """,
        (user_id,),
    ).fetchall()
    return [McpTokenInfo(**r) for r in rows]


def revoke_mcp_token(conn: Connection[DictRow], user_id: UUID, token_id: str) -> None:
    """Revoke one of the caller's mcp tokens (idempotent). Someone else's id is NOT_FOUND."""
    try:
        tid = UUID(token_id.strip())
    except ValueError:
        raise AppError("NOT_FOUND", "Token not found", status=404) from None
    row = conn.execute(
        "update api_tokens set revoked_at = coalesce(revoked_at, now()) "
        "where id = %s and user_id = %s and kind = 'mcp' returning id",
        (tid, user_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", "Token not found", status=404)
    forget_cached_tokens()  # /mcp caches resolved tokens for a few seconds: stop this one now
