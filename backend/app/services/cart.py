"""One active cart per user, one restaurant per cart. Every query is keyed by the caller's user_id."""
from __future__ import annotations

import hashlib
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app import clock
from app.config import DELIVERY_FEE, MAX_ITEM_QUANTITY
from app.errors import AppError
from app.models import CartItem, CartRestaurant, CartView, Diet, Dish, Profile
from app.services.eta import eta_minutes, haversine_km
from app.services.guardrails import dish_block, stricter_diet
from app.services.users import delivery_point, get_profile, normalize_allergens

_DISH_SQL = """
select d.id, d.restaurant_id, d.name, d.veg_type, d.jain_friendly, d.spice_level, d.allergens,
       d.price, d.prep_minutes, d.rating, r.name as r_name, r.is_open as r_is_open
from dishes d join restaurants r on r.id = d.restaurant_id
where d.id = %s
"""


def cart_hash(restaurant_id: str | None, lines: list[tuple[str, int]]) -> str:
    """sha256 over the restaurant and sorted (dish_id, qty) pairs; any change to the cart changes it."""
    canonical = (restaurant_id or "") + "|" + ";".join(f"{d}:{q}" for d, q in sorted(lines))
    return hashlib.sha256(canonical.encode()).hexdigest()


def cart_row(conn: Connection[DictRow], user_id: UUID, *, lock: bool = False) -> DictRow:
    """The user's cart row (created on first use); `lock` takes a row lock for writes.
    One round trip once the cart exists (the usual case)."""
    select = "select id, restaurant_id, session_allergens from carts where user_id = %s" + (" for update" if lock else "")
    row = conn.execute(select, (user_id,)).fetchone()
    if row is None:
        conn.execute("insert into carts (user_id) values (%s) on conflict (user_id) do nothing", (user_id,))
        row = conn.execute(select, (user_id,)).fetchone()
    assert row is not None
    return row


def session_allergens(conn: Connection[DictRow], user_id: UUID) -> list[str]:
    """Allergens declared this session (read-only; no cart row is created)."""
    row = conn.execute("select session_allergens from carts where user_id = %s", (user_id,)).fetchone()
    return list(row["session_allergens"]) if row else []


def avoid_set(profile_allergens: list[str], session: list[str]) -> list[str]:
    """Everything this user must not be served: profile allergens UNION session allergens."""
    return sorted(set(profile_allergens) | set(session))


def effective_diet(profile_diet: Diet, stated: Diet | None) -> Diet:
    """The diet to enforce: the profile's, or a stricter one the user stated in the chat."""
    return stricter_diet(profile_diet, stated) or profile_diet


def declare_session(conn: Connection[DictRow], cart: DictRow, exclude_allergens: list[str] | None) -> tuple[list[str], bool]:
    """Merge allergens the user mentioned into the cart's session allergens (they only grow).
    Returns the new session list and whether anything was added (then a rejection should still
    commit, so the declaration is kept)."""
    session = avoid_set(cart["session_allergens"], normalize_allergens(exclude_allergens or []))
    declared = session != sorted(cart["session_allergens"])
    if declared:
        conn.execute("update carts set session_allergens = %s where id = %s", (session, cart["id"]))
    return session, declared


def line_dish(li: DictRow) -> Dish:
    """A cart line as a Dish, for the guardrails."""
    return Dish(id=li["dish_id"], **{k: li[k] for k in Dish.model_fields if k != "id"})


def cart_lines(conn: Connection[DictRow], cart_id: UUID) -> list[DictRow]:
    """Cart items joined with their dishes and restaurant (r_* columns; one restaurant per cart), in
    a stable order."""
    return conn.execute(
        """
        select ci.dish_id, ci.quantity, d.name, d.price, d.veg_type, d.jain_friendly, d.spice_level,
               d.allergens, d.prep_minutes, d.rating, d.restaurant_id,
               r.name as r_name, r.is_open as r_is_open, r.city as r_city, r.lat as r_lat, r.lng as r_lng
        from cart_items ci join dishes d on d.id = ci.dish_id join restaurants r on r.id = d.restaurant_id
        where ci.cart_id = %s
        order by ci.dish_id
        """,
        (cart_id,),
    ).fetchall()


def view_cart(
    conn: Connection[DictRow], user_id: UUID, exclude_allergens: list[str] | None = None, diet: Diet | None = None
) -> CartView:
    """The caller's cart with subtotal, total and ETA. exclude_allergens are declared on the cart
    first; every item is flagged (blocked_reason) if it breaks profile + session allergens or the
    stricter of the profile and stated diet."""
    profile = get_profile(conn, user_id)
    cart = cart_row(conn, user_id, lock=bool(exclude_allergens))
    session, _ = declare_session(conn, cart, exclude_allergens)
    return build_view(profile, cart_lines(conn, cart["id"]), session, diet)


def build_view(profile: Profile, lines: list[DictRow], session: list[str], diet: Diet | None) -> CartView:
    """A CartView from already-loaded cart lines (no queries)."""
    applied = effective_diet(profile.diet, diet)
    avoid = avoid_set(profile.allergens, session)
    items = []
    for li in lines:
        block = dish_block(applied, avoid, line_dish(li))
        items.append(CartItem(
            dish_id=li["dish_id"], name=li["name"], unit_price=li["price"], quantity=li["quantity"],
            line_total=li["price"] * li["quantity"], veg_type=li["veg_type"], spice_level=li["spice_level"],
            allergens=li["allergens"], prep_minutes=li["prep_minutes"],
            blocked_reason=block.message if block else None,
        ))
    restaurant: CartRestaurant | None = None
    eta: int | None = None
    if lines:
        r = lines[0]
        restaurant = CartRestaurant(id=r["restaurant_id"], name=r["r_name"], is_open=r["r_is_open"])
        lat, lng = delivery_point(profile, r["r_city"])
        eta = eta_minutes(haversine_km(r["r_lat"], r["r_lng"], lat, lng), max(i.prep_minutes for i in items))
    subtotal = sum(i.line_total for i in items)
    fee = DELIVERY_FEE if items else 0
    total = subtotal + fee
    return CartView(
        restaurant=restaurant, items=items, item_count=sum(i.quantity for i in items), subtotal=subtotal,
        delivery_fee=fee, total=total, eta_minutes=eta, budget=profile.default_budget,
        over_budget=total > profile.default_budget, session_allergens=session, applied_diet=applied,
        has_conflicts=any(i.blocked_reason for i in items),
    )


def cart_summary(lines: list[DictRow]) -> str:
    """'Veg Biryani' / 'Veg Biryani x2 and Raita' / 'A, B and 2 more', for messages."""
    names = [li["name"] + (f" x{li['quantity']}" if li["quantity"] > 1 else "") for li in lines]
    if len(names) > 3:
        names = names[:2] + [f"{len(names) - 2} more"]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def add_to_cart(
    conn: Connection[DictRow],
    user_id: UUID,
    dish_id: str,
    quantity: int = 1,
    mode: Literal["add", "set"] = "add",
    replace_cart: bool = False,
    exclude_allergens: list[str] | None = None,
    diet: Diet | None = None,
) -> CartView:
    """Add (or set the quantity of) a dish. mode="set", quantity=0 removes it.

    exclude_allergens are merged into the cart's session_allergens (they only grow until the
    cart is cleared or an order is placed). Adding is guarded against profile UNION session
    allergens: ALLERGEN_CONFLICT / DIET_CONFLICT, RESTAURANT_CLOSED, CART_RESTAURANT_CONFLICT
    (unless replace_cart: the cart is never emptied without it). Removing is never blocked.
    """
    dish_id = dish_id.strip().upper()
    row = conn.execute(_DISH_SQL, (dish_id,)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", f"Dish {dish_id} not found", status=404)
    if mode == "add" and quantity < 1:
        raise AppError("VALIDATION_ERROR", "quantity must be at least 1 when adding", status=422)

    cart = cart_row(conn, user_id, lock=True)
    session, declared = declare_session(conn, cart, exclude_allergens)
    profile = get_profile(conn, user_id)
    lines = cart_lines(conn, cart["id"])
    current = next((li for li in lines if li["dish_id"] == dish_id), None)

    if mode == "set" and quantity == 0:
        if current is None:
            return build_view(profile, lines, session, diet)
        with conn.pipeline():  # both writes in one round trip
            conn.execute("delete from cart_items where cart_id = %s and dish_id = %s", (cart["id"], dish_id))
            _touch(conn, cart["id"])
        return build_view(profile, [li for li in lines if li["dish_id"] != dish_id], session, diet)

    dish = Dish(**{k: row[k] for k in Dish.model_fields})
    block = dish_block(effective_diet(profile.diet, diet), avoid_set(profile.allergens, session), dish)
    if block is not None:
        # commit=declared on every rejection below: an allergen declared in this call is kept
        # even though the add itself is refused (nothing else has been written yet).
        raise AppError(block.code, f"{dish.name} can't be added: {block.message}. Tell the user why and offer a "
                       "dish that fits their diet and allergens (get_menu marks them safe_for_you).",
                       status=409, commit=declared)
    if not row["r_is_open"]:
        raise AppError("RESTAURANT_CLOSED", f"{row['r_name']} is closed right now", status=409, commit=declared)

    replacing = bool(lines) and cart["restaurant_id"] not in (None, dish.restaurant_id)
    if replacing and not replace_cart:
        raise AppError(
            "CART_RESTAURANT_CONFLICT",
            f"Your cart has {cart_summary(lines)} from {lines[0]['r_name']}. {dish.name} is from {row['r_name']}, "
            "and a cart holds one restaurant. Ask the user whether to replace the cart; if they agree, call "
            "add_to_cart again with replace_cart=true.",
            status=409,
            commit=declared,
        )
    # Every check runs before the first cart write, so a committed rejection never keeps half an add.
    new_qty = quantity + (current["quantity"] if current and mode == "add" and not replacing else 0)
    if new_qty > MAX_ITEM_QUANTITY:
        raise AppError("VALIDATION_ERROR", f"At most {MAX_ITEM_QUANTITY} of one dish", status=422, commit=declared)
    with conn.pipeline():  # the writes in one round trip
        if replacing:
            conn.execute("delete from cart_items where cart_id = %s", (cart["id"],))
        conn.execute(
            """
            insert into cart_items (cart_id, dish_id, quantity) values (%s, %s, %s)
            on conflict (cart_id, dish_id) do update set quantity = excluded.quantity
            """,
            (cart["id"], dish_id, new_qty),
        )
        conn.execute(
            "update carts set restaurant_id = %s, updated_at = %s where id = %s",
            (dish.restaurant_id, clock.now(), cart["id"]),
        )
    return build_view(profile, cart_lines(conn, cart["id"]), session, diet)


def _touch(conn: Connection[DictRow], cart_id: UUID) -> None:
    """Bump updated_at, and forget the restaurant once the cart is empty."""
    conn.execute(
        """
        update carts set updated_at = %s,
          restaurant_id = case when exists (select 1 from cart_items where cart_id = %s) then restaurant_id end
        where id = %s
        """,
        (clock.now(), cart_id, cart_id),
    )


def clear_cart(conn: Connection[DictRow], user_id: UUID) -> CartView:
    """Remove every item from the caller's cart and forget the session allergens."""
    cart = cart_row(conn, user_id, lock=True)
    conn.execute("delete from cart_items where cart_id = %s", (cart["id"],))
    conn.execute("update carts set session_allergens = '{}' where id = %s", (cart["id"],))
    _touch(conn, cart["id"])
    return view_cart(conn, user_id)
