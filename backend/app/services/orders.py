"""Preview -> place (confirmation flow), track, cancel, list. Every query is keyed by user_id."""
from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app import clock
from app.config import (
    CANCELLABLE_STATUSES,
    DELIVERY_FEE,
    DEMO_TIME_COMPRESSED,
    HIGH_VALUE_THRESHOLD,
    ORDER_LIST_LIMIT,
    PREVIEW_TTL_MINUTES,
)
from app.errors import AppError
from app.models import (
    CartRestaurant,
    Diet,
    Order,
    OrderEvent,
    OrderLine,
    OrderList,
    OrderPreview,
    OrderSummary,
    Profile,
)
from app.services import simulator
from app.services.cart import avoid_set, cart_hash, cart_lines, cart_row, declare_session, effective_diet, line_dish
from app.services.eta import eta_minutes, haversine_km
from app.services.guardrails import dish_block, over_limit_block, spending_limit
from app.services.users import delivery_point, get_profile


def needs_high_value_ack(total: int) -> bool:
    """Totals strictly above the threshold need an explicit second confirmation."""
    return total > HIGH_VALUE_THRESHOLD


def _parse_uuid(value: str | UUID) -> UUID | None:
    """UUID from user input, or None if malformed."""
    if isinstance(value, UUID):
        return value
    try:
        return UUID(value.strip())
    except ValueError:
        return None


def _check_cart(profile: Profile, cart: DictRow, lines: list[DictRow],
                session: list[str], diet: Diet | None = None, *, declared: bool = False) -> dict[str, Any]:
    """Re-validate a cart right now: not empty, restaurant open, every dish safe against profile
    UNION session allergens and the stricter of the profile and stated diet. Returns the restaurant.
    declared: allergens were declared in this call, so a rejection still commits them."""
    restaurant_id = cart["restaurant_id"]
    avoid = avoid_set(profile.allergens, session)
    applied = effective_diet(profile.diet, diet)
    if not lines or restaurant_id is None:
        raise AppError("CART_EMPTY", "Your cart is empty", status=409, commit=declared)
    first = lines[0]  # every line joins its restaurant (one restaurant per cart)
    r = {"id": first["restaurant_id"], "name": first["r_name"], "is_open": first["r_is_open"],
         "city": first["r_city"], "lat": first["r_lat"], "lng": first["r_lng"]}
    for li in lines:
        # Profile or chat may have changed since the dish was added: check again, every time.
        block = dish_block(applied, avoid, line_dish(li))
        if block is not None:
            raise AppError(block.code, f"{li['name']} in your cart: {block.message}. Remove it first "
                           "(add_to_cart with quantity 0 and mode 'set'), then call preview_order again.",
                           status=409, commit=declared)
    if not r["is_open"]:
        raise AppError("RESTAURANT_CLOSED", f"{r['name']} is closed right now", status=409, commit=declared)
    return r


def preview_order(conn: Connection[DictRow], user_id: UUID, exclude_allergens: list[str] | None = None,
                  diet: Diet | None = None, max_total: int | None = None) -> OrderPreview:
    """Validate the cart and store a preview; its id is the confirmation_id (valid 10 minutes).
    exclude_allergens / diet / max_total: what the user said in this chat (allergens are kept on the cart).
    A total above the limit (budget, or a lower max_total) still previews, marked over_limit."""
    profile = get_profile(conn, user_id)
    cart = cart_row(conn, user_id, lock=True)
    session, declared = declare_session(conn, cart, exclude_allergens)
    lines = cart_lines(conn, cart["id"])
    r = _check_cart(profile, cart, lines, session, diet, declared=declared)

    items = [
        OrderLine(dish_id=li["dish_id"], name=li["name"], unit_price=li["price"], quantity=li["quantity"],
                  line_total=li["price"] * li["quantity"])
        for li in lines
    ]
    subtotal = sum(i.line_total for i in items)
    total = subtotal + DELIVERY_FEE
    lat, lng = delivery_point(profile, r["city"])
    eta = eta_minutes(haversine_km(r["lat"], r["lng"], lat, lng), max(li["prep_minutes"] for li in lines))
    now = clock.now()
    expires_at = now + timedelta(minutes=PREVIEW_TTL_MINUTES)
    row = conn.execute(
        """
        insert into order_previews (user_id, restaurant_id, cart_hash, items, subtotal, delivery_fee, total,
                                    eta_minutes, requires_high_value_ack, created_at, expires_at)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        returning id
        """,
        (
            user_id, r["id"], cart_hash(r["id"], [(li["dish_id"], li["quantity"]) for li in lines]),
            Jsonb([i.model_dump() for i in items]), subtotal, DELIVERY_FEE, total, eta,
            needs_high_value_ack(total), now, expires_at,
        ),
    ).fetchone()
    assert row is not None
    return OrderPreview(
        confirmation_id=row["id"], restaurant=CartRestaurant(id=r["id"], name=r["name"], is_open=r["is_open"]),
        items=items, subtotal=subtotal, delivery_fee=DELIVERY_FEE, total=total, eta_minutes=eta,
        requires_high_value_ack=needs_high_value_ack(total), high_value_threshold=HIGH_VALUE_THRESHOLD,
        delivery_address=profile.address_line, budget=profile.default_budget,
        over_budget=total > profile.default_budget, max_total=max_total,
        limit=spending_limit(profile.default_budget, max_total),
        over_limit=total > spending_limit(profile.default_budget, max_total), session_allergens=session,
        expires_at=expires_at,
    )


def place_order(
    conn: Connection[DictRow], user_id: UUID, confirmation_id: str | UUID, confirm_high_value: bool = False,
    exclude_allergens: list[str] | None = None, diet: Diet | None = None,
    max_total: int | None = None, confirm_over_limit: bool = False,
) -> Order:
    """Turn a valid preview into an order, atomically.

    Requires: the preview is this user's, unused, unexpired, the live cart still hashes the same,
    the restaurant is open, every dish is still safe, confirm_high_value if total > 2000, and
    confirm_over_limit if total is above the budget or the stated max_total (confirm_high_value counts).
    The address is snapshotted from the profile. Order + items + first event + preview used +
    cart cleared happen in one transaction: all or nothing.
    """
    cid = _parse_uuid(confirmation_id)
    if cid is None:
        raise AppError("CONFIRMATION_INVALID", "That confirmation id is not valid. Call preview_order, show the preview to the user, and after their yes call place_order with its confirmation_id.", status=400)
    # Declared before (outside) the order's own transaction, so a rejection below keeps it.
    cart = cart_row(conn, user_id, lock=True)
    session, declared = declare_session(conn, cart, exclude_allergens)

    try:
        with conn.transaction():
            preview = conn.execute(
                "select * from order_previews where id = %s and user_id = %s for update", (cid, user_id)
            ).fetchone()
            if preview is None:
                raise AppError("CONFIRMATION_INVALID", "That confirmation id is not valid. Call preview_order, show the preview to the user, and after their yes call place_order with its confirmation_id.", status=400)
            if preview["used_at"] is not None:
                raise AppError("CONFIRMATION_INVALID", "That confirmation was already used to place an order. To order again, call preview_order "
                                 "for a new confirmation_id and ask the user again.", status=409)
            now = clock.now()
            if now >= preview["expires_at"]:
                raise AppError("CONFIRMATION_EXPIRED", "That confirmation expired. Preview the order again.", status=409)

            profile = get_profile(conn, user_id)
            lines = cart_lines(conn, cart["id"])
            live_hash = cart_hash(cart["restaurant_id"], [(li["dish_id"], li["quantity"]) for li in lines])
            if live_hash != preview["cart_hash"]:
                raise AppError("CART_CHANGED", "The cart changed after this preview, so its confirmation_id no longer "
                               "matches. Call preview_order again, show the new preview, and after the user's yes "
                               "call place_order with the new confirmation_id.", status=409)
            r = _check_cart(profile, cart, lines, session, diet, declared=declared)
            if preview["requires_high_value_ack"] and not confirm_high_value:
                raise AppError(
                    "HIGH_VALUE_ACK_REQUIRED",
                    f"Order total Rs {preview['total']} is above Rs {HIGH_VALUE_THRESHOLD}. Ask the user to confirm "
                    "this amount a second time; if they agree, call place_order again with confirm_high_value=true.",
                    status=409,
                )
            over = over_limit_block(preview["total"], profile.default_budget, max_total,
                                    confirm_over_limit or confirm_high_value)
            if over is not None:
                raise AppError(over.code, over.message, status=409)

            lat, lng = delivery_point(profile, r["city"])
            order = conn.execute(
                """
                insert into orders (user_id, restaurant_id, confirmation_id, status, subtotal, delivery_fee, total,
                                    eta_minutes, delivery_address, delivery_lat, delivery_lng, placed_at, updated_at)
                values (%s, %s, %s, 'PLACED', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                returning id
                """,
                (user_id, r["id"], cid, preview["subtotal"], preview["delivery_fee"], preview["total"],
                 preview["eta_minutes"], profile.address_line, lat, lng, now, now),
            ).fetchone()
            assert order is not None
            with conn.cursor() as cur:
                cur.executemany(
                    "insert into order_items (order_id, dish_id, dish_name, unit_price, quantity) values (%s, %s, %s, %s, %s)",
                    [(order["id"], i["dish_id"], i["name"], i["unit_price"], i["quantity"]) for i in preview["items"]],
                )
            conn.execute("insert into order_events (order_id, status, at) values (%s, 'PLACED', %s)", (order["id"], now))
            conn.execute("update order_previews set used_at = %s where id = %s", (now, cid))
            conn.execute("delete from cart_items where cart_id = %s", (cart["id"],))
            conn.execute(
                "update carts set restaurant_id = null, session_allergens = '{}', updated_at = %s where id = %s",
                (now, cart["id"]),
            )
    except AppError as exc:
        exc.commit = exc.commit or declared  # keep the allergens just declared
        raise
    return get_order(conn, user_id, order["id"])


def get_order(conn: Connection[DictRow], user_id: UUID, order_id: str | UUID) -> Order:
    """One of the caller's orders, with status advanced to now (track_order)."""
    oid = _parse_uuid(order_id)
    if oid is None or simulator.advance(conn, user_id, oid) is None:
        raise AppError("NOT_FOUND", "Order not found", status=404)
    o = conn.execute(
        """
        select o.*, r.name as restaurant_name
        from orders o join restaurants r on r.id = o.restaurant_id
        where o.id = %s and o.user_id = %s
        """,
        (oid, user_id),
    ).fetchone()
    assert o is not None
    items = conn.execute(
        "select dish_id, dish_name, unit_price, quantity from order_items where order_id = %s order by dish_id", (oid,)
    ).fetchall()
    events = conn.execute(
        "select status, at from order_events where order_id = %s order by at, id", (oid,)
    ).fetchall()
    return Order(
        id=o["id"], restaurant_id=o["restaurant_id"], restaurant_name=o["restaurant_name"], status=o["status"],
        items=[OrderLine(dish_id=i["dish_id"], name=i["dish_name"], unit_price=i["unit_price"], quantity=i["quantity"],
                         line_total=i["unit_price"] * i["quantity"]) for i in items],
        subtotal=o["subtotal"], delivery_fee=o["delivery_fee"], total=o["total"], eta_minutes=o["eta_minutes"],
        estimated_delivery_at=o["placed_at"] + timedelta(minutes=o["eta_minutes"]),
        simulated_delivery_at=None if o["status"] == "CANCELLED" else simulator.simulated_delivery_at(o["placed_at"]),
        demo_time_compressed=DEMO_TIME_COMPRESSED,
        delivery_address=o["delivery_address"], placed_at=o["placed_at"], cancelled_at=o["cancelled_at"],
        can_cancel=o["status"] in CANCELLABLE_STATUSES,
        events=[OrderEvent(status=e["status"], at=e["at"]) for e in events],
    )


def track_order(conn: Connection[DictRow], user_id: UUID, order_id: str | UUID | None = None) -> Order:
    """One of the caller's orders by id, or their most recent order when no id is given."""
    if order_id is None or (isinstance(order_id, str) and not order_id.strip()):
        latest = conn.execute(
            "select id from orders where user_id = %s order by placed_at desc limit 1", (user_id,)
        ).fetchone()
        if latest is None:
            raise AppError("NOT_FOUND", "You have no orders yet", status=404)
        order_id = latest["id"]
    return get_order(conn, user_id, order_id)


def cancel_order(conn: Connection[DictRow], user_id: UUID, order_id: str | UUID) -> Order:
    """Cancel one of the caller's orders; only allowed while PLACED or ACCEPTED (as of now)."""
    oid = _parse_uuid(order_id)
    status = simulator.advance(conn, user_id, oid) if oid else None  # locks the row and catches up first
    if oid is None or status is None:
        raise AppError("NOT_FOUND", "Order not found", status=404)
    if status not in CANCELLABLE_STATUSES:
        raise AppError("CANCEL_NOT_ALLOWED", f"Order is {status}; it can only be cancelled before preparation starts.", status=409)
    now = clock.now()
    conn.execute(
        "update orders set status = 'CANCELLED', cancelled_at = %s, updated_at = %s where id = %s and user_id = %s",
        (now, now, oid, user_id),
    )
    conn.execute("insert into order_events (order_id, status, at) values (%s, 'CANCELLED', %s)", (oid, now))
    return get_order(conn, user_id, oid)


def list_orders(conn: Connection[DictRow], user_id: UUID, limit: int = ORDER_LIST_LIMIT) -> OrderList:
    """The caller's most recent orders, each advanced to now."""
    ids = conn.execute(
        "select id from orders where user_id = %s order by placed_at desc limit %s", (user_id, limit)
    ).fetchall()
    for row in ids:
        simulator.advance(conn, user_id, row["id"])
    rows = conn.execute(
        """
        select o.id, r.name as restaurant_name, o.status, o.total, o.placed_at,
               (select coalesce(sum(quantity), 0) from order_items oi where oi.order_id = o.id) as item_count
        from orders o join restaurants r on r.id = o.restaurant_id
        where o.user_id = %s
        order by o.placed_at desc
        limit %s
        """,
        (user_id, limit),
    ).fetchall()
    return OrderList(orders=[OrderSummary(**r) for r in rows])
