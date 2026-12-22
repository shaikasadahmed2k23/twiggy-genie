"""GET / PUT /api/profile: always the caller's own profile; there is no user id parameter."""
from __future__ import annotations

from fastapi import APIRouter

from app.auth.deps import CurrentUser, DbConn
from app.models import Profile, ProfileUpdate
from app.services import users

router = APIRouter(prefix="/api/profile", tags=["profile"])


@router.get("")
def read_profile(user: CurrentUser, conn: DbConn) -> Profile:
    """Return the authenticated user's profile."""
    return users.get_profile(conn, user.id)


@router.put("")
def write_profile(body: ProfileUpdate, user: CurrentUser, conn: DbConn) -> Profile:
    """Update the authenticated user's profile (only the fields provided)."""
    return users.update_profile(conn, user.id, body)
