"""GET /api/cart, POST /api/cart/items, DELETE /api/cart: always the caller's own cart."""
from __future__ import annotations

from fastapi import APIRouter

from app.auth.deps import CurrentUser, DbConn
from app.models import AddToCartIn, CartView
from app.services import cart

router = APIRouter(prefix="/api/cart", tags=["cart"])


@router.get("")
def view_cart(user: CurrentUser, conn: DbConn) -> CartView:
    """The caller's cart with totals and ETA."""
    return cart.view_cart(conn, user.id)


@router.post("/items")
def add_item(body: AddToCartIn, user: CurrentUser, conn: DbConn) -> CartView:
    """Add or set a dish's quantity (mode="set", quantity=0 removes it)."""
    return cart.add_to_cart(
        conn, user.id, body.dish_id, body.quantity, body.mode, body.replace_cart, body.exclude_allergens
    )


@router.delete("")
def clear(user: CurrentUser, conn: DbConn) -> CartView:
    """Empty the caller's cart."""
    return cart.clear_cart(conn, user.id)
