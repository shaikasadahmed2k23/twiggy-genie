"""FastAPI dependency that turns `Authorization: Bearer <token>` into the current user."""
from __future__ import annotations

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Connection
from psycopg.rows import DictRow

from app.auth.tokens import AuthUser, resolve_token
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


CurrentUser = Annotated[AuthUser, Depends(current_user)]
WebUser = Annotated[AuthUser, Depends(web_user)]
DbConn = Annotated[Connection[DictRow], Depends(get_conn)]
