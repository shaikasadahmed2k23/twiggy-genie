"""Opaque bearer tokens: random strings handed to the client, stored only as peppered hashes."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from pydantic import BaseModel

from app.config import TOKEN_BYTES, TOKEN_PREFIX, get_settings

TokenKind = Literal["web", "mcp", "eval"]


class AuthUser(BaseModel):
    """The authenticated caller, as resolved from a bearer token."""

    id: UUID
    email: str | None
    is_eval_user: bool
    token_expires_at: datetime | None = None


def hash_token(token: str) -> str:
    """HMAC-SHA256(TOKEN_PEPPER, token) as hex. Only this value is ever stored.

    HMAC is the standard way to combine a secret pepper with SHA-256: a stolen DB dump is
    useless without the pepper, which lives only in the server's environment.
    """
    pepper = get_settings().token_pepper.get_secret_value().encode()
    return hmac.new(pepper, token.encode(), hashlib.sha256).hexdigest()


def issue_token(conn: Connection[DictRow], user_id: UUID, kind: TokenKind, ttl_hours: int) -> str:
    """Create a token for user_id, store its hash, and return the plaintext (shown once)."""
    token = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
    expires_at = datetime.now(UTC) + timedelta(hours=ttl_hours)
    conn.execute(
        "insert into api_tokens (user_id, token_hash, kind, expires_at) values (%s, %s, %s, %s)",
        (user_id, hash_token(token), kind, expires_at),
    )
    return token


def resolve_token(
    conn: Connection[DictRow], token: str, kinds: Collection[TokenKind] | None = None
) -> AuthUser | None:
    """Return the user owning a live (not revoked, not expired) token, else None.

    kinds, if given, also requires the token to be one of those kinds (e.g. /mcp takes mcp + eval).
    """
    if not token or len(token) > 256:
        return None
    row = conn.execute(
        """
        select u.id, u.email, u.is_eval_user, t.expires_at as token_expires_at
        from api_tokens t join users u on u.id = t.user_id
        where t.token_hash = %s
          and t.revoked_at is null
          and (t.expires_at is null or t.expires_at > now())
          and (%s::text[] is null or t.kind::text = any(%s::text[]))
        """,
        (hash_token(token), list(kinds) if kinds is not None else None, list(kinds) if kinds is not None else None),
    ).fetchone()
    return AuthUser(**row) if row else None


# ---------- short in-process cache for /mcp ----------
# Every MCP request authenticates; one turn of Genie makes several. Remembering a resolved token for
# a few seconds saves a database round trip per request. Revoking (in this process) clears it, an
# expiring token is never kept past its expiry, and the cache only ever answers for live tokens.

_resolved: dict[str, tuple[AuthUser, float]] = {}  # token hash -> (user, monotonic deadline)
_RESOLVED_MAX = 5000


def cached_user(token: str) -> AuthUser | None:
    """A recently resolved live token's user, if still cached."""
    hit = _resolved.get(hash_token(token))
    if hit is None or hit[1] <= monotonic():
        return None
    return hit[0]


def remember_user(token: str, user: AuthUser, ttl_seconds: float) -> None:
    """Cache a resolved token for at most ttl_seconds, and never past the token's own expiry."""
    if ttl_seconds <= 0:
        return
    ttl = ttl_seconds
    if user.token_expires_at is not None:
        ttl = min(ttl, (user.token_expires_at - datetime.now(UTC)).total_seconds())
    if ttl <= 0:
        return
    if len(_resolved) >= _RESOLVED_MAX:
        _resolved.clear()
    _resolved[hash_token(token)] = (user, monotonic() + ttl)


def forget_cached_tokens() -> None:
    """Drop every cached token (after a revoke, so it stops working at once)."""
    _resolved.clear()
