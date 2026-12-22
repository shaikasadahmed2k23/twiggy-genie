"""GET /api/restaurants (search) and GET /api/restaurants/{id}/menu."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.auth.deps import CurrentUser, DbConn
from app.models import Menu, SearchParams, SearchResult
from app.services import search

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])


@router.get("")
def search_restaurants(params: Annotated[SearchParams, Query()], user: CurrentUser, conn: DbConn) -> SearchResult:
    """Search with the caller's diet and allergens always applied."""
    return search.search_restaurants(conn, user.id, params)


@router.get("/{restaurant_id}/menu")
def get_menu(restaurant_id: str, user: CurrentUser, conn: DbConn) -> Menu:
    """Full menu, each dish flagged safe_for_you for the caller."""
    return search.get_menu(conn, user.id, restaurant_id)
