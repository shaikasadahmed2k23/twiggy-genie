"""POST /api/auth/signup and /api/auth/login."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, EmailStr, Field

from app.auth.deps import DbConn
from app.config import MIN_PASSWORD_LENGTH
from app.ratelimit import limit_login, limit_signup
from app.services import users

router = APIRouter(prefix="/api/auth", tags=["auth"])


class SignupIn(BaseModel):
    """Signup body."""

    email: EmailStr
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=128)
    name: str | None = Field(None, max_length=80)


class LoginIn(BaseModel):
    """Login body."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenOut(BaseModel):
    """A freshly issued bearer token."""

    token: str
    user_id: UUID


@router.post("/signup", status_code=status.HTTP_201_CREATED, dependencies=[Depends(limit_signup)])
def signup(body: SignupIn, conn: DbConn) -> TokenOut:
    """Create an account and return a web token."""
    user_id, token = users.signup(conn, body.email, body.password, body.name)
    return TokenOut(token=token, user_id=user_id)


@router.post("/login")
def login(body: LoginIn, request: Request, conn: DbConn) -> TokenOut:
    """Exchange email + password for a new web token (limited per IP and per email)."""
    limit_login(request, body.email)
    user_id, token = users.login(conn, body.email, body.password)
    return TokenOut(token=token, user_id=user_id)
