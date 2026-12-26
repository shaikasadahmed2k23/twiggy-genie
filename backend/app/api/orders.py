"""Order routes: preview, place, list, track, live tracking stream, cancel. Always the caller's own orders."""
from __future__ import annotations

from collections.abc import AsyncIterator
from time import monotonic
from uuid import UUID

import anyio
from fastapi import APIRouter, status
from fastapi.responses import StreamingResponse

from app import config, db
from app.api.sse import PING, SSE_HEADERS, sse
from app.auth.deps import CurrentUser, DbConn, StreamUser
from app.models import Order, OrderList, OrderPreview, PlaceOrderIn, PreviewOrderIn
from app.services import orders

TERMINAL_STATUSES = frozenset({"DELIVERED", "CANCELLED"})

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("/preview")
def preview(user: CurrentUser, conn: DbConn, body: PreviewOrderIn | None = None) -> OrderPreview:
    """Validate the cart and return a confirmation_id (valid 10 minutes). Optional body:
    {"exclude_allergens": [...], "diet": "...", "max_total": 150} from the chat, checked against the cart."""
    body = body or PreviewOrderIn()
    return orders.preview_order(conn, user.id, body.exclude_allergens, body.diet, body.max_total)


@router.post("", status_code=status.HTTP_201_CREATED)
def place(body: PlaceOrderIn, user: CurrentUser, conn: DbConn) -> Order:
    """Place the previewed order. Needs confirm_high_value=true above ₹2,000, and confirm_over_limit=true
    above the budget or the stated max_total."""
    return orders.place_order(conn, user.id, body.confirmation_id, body.confirm_high_value,
                              body.exclude_allergens, body.diet, body.max_total, body.confirm_over_limit)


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


def _track(user_id: UUID, order_id: str) -> Order:
    """Read (and lazily advance) one of the user's orders in its own short transaction."""
    with db.transaction() as conn:
        return orders.track_order(conn, user_id, order_id)


async def status_stream(user_id: UUID, first: Order, order_id: str) -> AsyncIterator[str]:
    """`order` events: the order now, then again on every status change, until DELIVERED or
    CANCELLED (or ORDER_STREAM_MAX_SECONDS). An SSE ping comment keeps a quiet stream open."""
    order, last_status = first, None
    started = last_sent = monotonic()
    while True:
        if order.status != last_status:
            yield sse("order", order.model_dump(mode="json"))
            last_status, last_sent = order.status, monotonic()
        if order.status in TERMINAL_STATUSES or monotonic() - started > config.ORDER_STREAM_MAX_SECONDS:
            return
        if monotonic() - last_sent > config.ORDER_STREAM_PING_SECONDS:
            yield PING
            last_sent = monotonic()
        await anyio.sleep(config.ORDER_STREAM_POLL_SECONDS)
        order = await anyio.to_thread.run_sync(_track, user_id, order_id)


@router.get("/{order_id}/stream")
async def stream(order_id: str, user: StreamUser) -> StreamingResponse:
    """Live tracking (SSE): an `order` event now and on every status change until DELIVERED or
    CANCELLED. Someone else's order is a normal 404 before the stream starts."""
    first = await anyio.to_thread.run_sync(_track, user.id, order_id)
    return StreamingResponse(status_stream(user.id, first, order_id), media_type="text/event-stream",
                             headers=SSE_HEADERS)
