"""Order routes: preview, place, list, track, cancel. Always the caller's own orders."""
from __future__ import annotations

from fastapi import APIRouter, status

from app.auth.deps import CurrentUser, DbConn
from app.models import Order, OrderList, OrderPreview, PlaceOrderIn
from app.services import orders

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("/preview")
def preview(user: CurrentUser, conn: DbConn) -> OrderPreview:
    """Validate the cart and return a confirmation_id (valid 10 minutes)."""
    return orders.preview_order(conn, user.id)


@router.post("", status_code=status.HTTP_201_CREATED)
def place(body: PlaceOrderIn, user: CurrentUser, conn: DbConn) -> Order:
    """Place the previewed order. Needs confirm_high_value=true above ₹2,000."""
    return orders.place_order(conn, user.id, body.confirmation_id, body.confirm_high_value)


@router.get("")
def list_mine(user: CurrentUser, conn: DbConn) -> OrderList:
    """The caller's recent orders, newest first."""
    return orders.list_orders(conn, user.id)


@router.get("/{order_id}")
def track(order_id: str, user: CurrentUser, conn: DbConn) -> Order:
    """One order with its live status and timeline."""
    return orders.get_order(conn, user.id, order_id)


@router.post("/{order_id}/cancel")
def cancel(order_id: str, user: CurrentUser, conn: DbConn) -> Order:
    """Cancel while PLACED or ACCEPTED; otherwise CANCEL_NOT_ALLOWED."""
    return orders.cancel_order(conn, user.id, order_id)
