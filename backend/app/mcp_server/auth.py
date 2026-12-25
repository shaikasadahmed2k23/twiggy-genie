"""Bearer auth for /mcp: an ASGI middleware that resolves the token and puts the user in a contextvar.

Tools read the caller ONLY from `current_user()`. No tool takes a user id, email or token argument,
so nothing a model writes into tool arguments can act as another user.
"""
from __future__ import annotations

import json
from contextvars import ContextVar

import anyio
from starlette.types import ASGIApp, Receive, Scope, Send

from app import db
from app.auth.tokens import AuthUser, TokenKind, cached_user, remember_user, resolve_token
from app.config import MCP_AUTH_CACHE_SECONDS
from app.errors import AppError, error_body

# Token kinds accepted on /mcp. Eval tokens (POST /api/eval/token) are the hidden-test contract.
MCP_TOKEN_KINDS: tuple[TokenKind, ...] = ("mcp", "eval")

_current_user: ContextVar[AuthUser | None] = ContextVar("mcp_current_user", default=None)


def current_user() -> AuthUser:
    """The authenticated caller of this MCP request (set by McpAuthMiddleware)."""
    user = _current_user.get()
    if user is None:  # only reachable if a tool runs outside the middleware
        raise AppError("UNAUTHORIZED", "Missing bearer token", status=401)
    return user


def current_user_or_none() -> AuthUser | None:
    """The authenticated caller, or None outside an authenticated /mcp request."""
    return _current_user.get()


def bearer_token(scope: Scope) -> str | None:
    """The token from `Authorization: Bearer <token>`, or None if absent or another scheme."""
    for key, value in scope.get("headers", []):
        if key == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            token = token.strip()
            return token if scheme.lower() == "bearer" and token else None
    return None


def _resolve(token: str) -> AuthUser | None:
    """Look the token up in its own short transaction (runs in a worker thread)."""
    with db.transaction() as conn:
        return resolve_token(conn, token, MCP_TOKEN_KINDS)


async def _unauthorized(send: Send, message: str) -> None:
    """401 in the standard error shape, with the WWW-Authenticate challenge clients expect."""
    body = json.dumps(error_body("UNAUTHORIZED", message)).encode()
    await send({
        "type": "http.response.start",
        "status": 401,
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"www-authenticate", b"Bearer"),
        ],
    })
    await send({"type": "http.response.body", "body": body})


class McpAuthMiddleware:
    """Wraps only the /mcp app: no valid mcp/eval token, no MCP."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the MCP transport app."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Authenticate, then run the request with the user in the contextvar."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = bearer_token(scope)
        if token is None:
            await _unauthorized(send, "Missing bearer token. Get one from POST /api/eval/token.")
            return
        user = cached_user(token)
        if user is None:
            user = await anyio.to_thread.run_sync(_resolve, token)
            if user is not None:
                remember_user(token, user, MCP_AUTH_CACHE_SECONDS)
        if user is None:
            await _unauthorized(send, "Invalid or expired token")
            return
        reset = _current_user.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            _current_user.reset(reset)
