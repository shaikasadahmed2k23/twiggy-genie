"""FastAPI dependency that turns `Authorization: Bearer <token>` into the current user."""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Connection
from psycopg.rows import DictRow

from app import db
from app.auth.tokens import AuthUser, TokenKind, resolve_token
from app.db import get_conn
from app.errors import AppError

_bearer = HTTPBearer(auto_error=False)  # we raise our own 401 in the standard error shape


def current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    conn: Annotated[Connection[DictRow], Depends(get_conn)],
) -> AuthUser:
    """Resolve the bearer token or fail with 401 UNAUTHORIZED."""
    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials:
        raise AppError("UNAUTHORIZED", "Missing bearer token", status=401)
    user = resolve_token(conn, creds.credentials.strip())
    if user is None:
        raise AppError("UNAUTHORIZED", "Invalid or expired token", status=401)
    return user


def web_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    conn: Annotated[Connection[DictRow], Depends(get_conn)],
) -> AuthUser:
    """Like current_user, but only a web login token will do (account actions such as managing
    MCP tokens). Eval and MCP tokens get 401."""
    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials:
        raise AppError("UNAUTHORIZED", "Missing bearer token", status=401)
    user = resolve_token(conn, creds.credentials.strip(), ("web",))
    if user is None:
        raise AppError("UNAUTHORIZED", "This needs a valid login token (from /api/auth/login)", status=401)
    return user


def _short_lived(creds: HTTPAuthorizationCredentials | None, kinds: tuple[TokenKind, ...] | None, invalid: str) -> AuthUser:
    """Resolve the token in its own short transaction (looked up via db at call time)."""
    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials:
        raise AppError("UNAUTHORIZED", "Missing bearer token", status=401)
    with db.transaction() as conn:
        user = resolve_token(conn, creds.credentials.strip(), kinds)
    if user is None:
        raise AppError("UNAUTHORIZED", invalid, status=401)
    return user


def stream_user(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> AuthUser:
    """Like current_user, for long streams: holds no DB connection for the stream's lifetime."""
    return _short_lived(creds, None, "Invalid or expired token")


def stream_web_user(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> AuthUser:
    """Like web_user, for long streams (Genie chat): holds no DB connection while streaming."""
    return _short_lived(creds, ("web",), "This needs a valid login token (from /api/auth/login)")


CurrentUser = Annotated[AuthUser, Depends(current_user)]
StreamUser = Annotated[AuthUser, Depends(stream_user)]
StreamWebUser = Annotated[AuthUser, Depends(stream_web_user)]
WebUser = Annotated[AuthUser, Depends(web_user)]
DbConn = Annotated[Connection[DictRow], Depends(get_conn)]
