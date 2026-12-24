"""GET /api/suggestions: starter prompts for an empty chat, from dishes the caller can order."""
from __future__ import annotations

from fastapi import APIRouter

from app.auth.deps import CurrentUser, DbConn
from app.services.suggestions import Suggestions, suggestions_for

router = APIRouter(prefix="/api/suggestions", tags=["chat"])


@router.get("")
def suggestions(user: CurrentUser, conn: DbConn) -> Suggestions:
    """Up to 4 prompts built from safe dishes at open restaurants in the caller's city."""
    return suggestions_for(conn, user.id)
