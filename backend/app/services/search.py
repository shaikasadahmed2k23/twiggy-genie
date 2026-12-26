"""Restaurant search and menus. The profile's diet + allergens are always applied, server-side.

Filtering by diet/allergen is done in Python with the guardrail functions (not re-implemented in
SQL), so there is exactly one definition of "safe". A city has ~20 restaurants x 25 dishes, so
fetching its dishes in one query and filtering in memory is cheap.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import MILD_MAX_SPICE, SEARCH_DISHES_PER_RESTAURANT, SPICY_MIN_SPICE
from app.errors import AppError
from app.models import Dish, Menu, MenuDish, RestaurantInfo, SearchDish, SearchParams, SearchRestaurant, SearchResult
from app.services.eta import eta_minutes, haversine_km
from app.services.cart import avoid_set, effective_diet, session_allergens
from app.services.guardrails import dish_block
from app.services.hours import hours_status
from app.services.users import (
    delivery_point,
    get_profile,
    normalize_allergens,
    normalize_city,
    profile_cursor,
    profile_from_row,
)

_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "with", "in", "near", "me", "some", "for", "of", "to", "i", "want",
    "something", "anything", "dish", "dishes", "food", "order", "get", "please", "like", "would",
})
# Intent phrases become filters and are removed before text matching. Mild is checked first so
# "not spicy" is read as mild, not as "spicy".
_MILD_RE = re.compile(r"\b(?:(?:less|not|non|no|low)[\s-]+spic(?:y|e)|mild)\b")
_SPICY_RE = re.compile(r"\b(?:spicy|hot|teekha|teekhi)\b")
# Diet comes from the profile, so diet words in the text must not narrow or widen the match.
_DIET_RE = re.compile(r"\b(?:non[\s-]*veg(?:etarian)?|veg(?:etarian|gie)?|jain|eggetarian)\b")

_RESTAURANT_COLS = """
  r.id as r_id, r.name as r_name, r.city as r_city, r.cuisine as r_cuisine, r.rating as r_rating,
  r.price_band as r_price_band, r.is_open as r_is_open, r.open_hours as r_open_hours,
  r.description as r_description, r.lat as r_lat, r.lng as r_lng
"""
_DISH_COLS = """
  d.id, d.restaurant_id, d.name, d.veg_type, d.jain_friendly, d.spice_level, d.allergens,
  d.price, d.prep_minutes, d.rating
"""

# Hard filters that don't involve user safety go to SQL; null params mean "no filter".
_SEARCH_SQL = f"""
select {_RESTAURANT_COLS}, {_DISH_COLS}
from restaurants r join dishes d on d.restaurant_id = r.id
where lower(r.city) = lower(%(city)s)
  and (not %(open_only)s or r.is_open)
  and (%(cuisine)s::text is null or r.cuisine ilike '%%' || %(cuisine)s || '%%')
  and (%(min_rating)s::numeric is null or r.rating >= %(min_rating)s)
  and (%(max_price)s::int is null or d.price <= %(max_price)s)
  and (%(min_spice)s::int is null or d.spice_level >= %(min_spice)s)
  and (%(max_spice)s::int is null or d.spice_level <= %(max_spice)s)
"""


@dataclass(frozen=True)
class QueryIntent:
    """What a free-text query means: words to match plus the spice range to apply."""

    words: list[str]
    min_spice: int | None
    max_spice: int | None


def interpret_query(query: str | None, min_spice: int | None = None, max_spice: int | None = None) -> QueryIntent:
    """Turn "spicy"/"mild" into spice filters, drop diet and filler words, return the words left.

    Explicit min_spice / max_spice always win; an implied bound that would contradict an explicit
    one is dropped rather than producing an empty range.
    """
    text = (query or "").lower()
    implied_max = MILD_MAX_SPICE if _MILD_RE.search(text) else None
    text = _MILD_RE.sub(" ", text)
    implied_min = SPICY_MIN_SPICE if _SPICY_RE.search(text) else None
    text = _SPICY_RE.sub(" ", _DIET_RE.sub(" ", text))
    words = list(dict.fromkeys(w for w in re.findall(r"[a-z0-9]+", text) if w not in _STOPWORDS))

    lo = min_spice if min_spice is not None else implied_min
    hi = max_spice if max_spice is not None else implied_max
    if lo is not None and hi is not None and lo > hi:
        if min_spice is None:
            lo = None
        else:
            hi = None
    return QueryIntent(words=words, min_spice=lo, max_spice=hi)


def match_score(words: list[str], restaurant_name: str, cuisine: str, dish_name: str) -> int:
    """How many query words start a word in the restaurant name, cuisine or dish name (ANY-match)."""
    haystack = f"{restaurant_name} {cuisine} {dish_name}".lower()
    return sum(1 for w in words if re.search(r"\b" + re.escape(w), haystack))


def restaurant_info(row: dict[str, Any]) -> RestaurantInfo:
    """Build RestaurantInfo from r_-prefixed columns. description -> untrusted_description; open_now and
    hours_note from open_hours at the current India time."""
    hours = hours_status(row["r_open_hours"])
    return RestaurantInfo(
        id=row["r_id"], name=row["r_name"], city=row["r_city"], cuisine=row["r_cuisine"],
        rating=row["r_rating"], price_band=row["r_price_band"], is_open=row["r_is_open"],
        open_hours=row["r_open_hours"], open_now=hours.open_now, hours_note=hours.note,
        untrusted_description=row["r_description"],
    )


def search_restaurants(conn: Connection[DictRow], user_id: UUID, params: SearchParams) -> SearchResult:
    """Restaurants in a city with dishes this user can safely eat that match the filters."""
    with conn.pipeline():  # profile and session allergens in one round trip
        profile_cur = profile_cursor(conn, user_id)
        session_cur = conn.execute("select session_allergens from carts where user_id = %s", (user_id,))
    profile = profile_from_row(profile_cur.fetchone())
    session_row = session_cur.fetchone()
    session = list(session_row["session_allergens"]) if session_row else []
    city = normalize_city(params.city) if params.city else profile.city
    avoid = avoid_set(profile.allergens, session + normalize_allergens(params.exclude_allergens))
    diet = effective_diet(profile.diet, params.diet)
    intent = interpret_query(params.query, params.min_spice, params.max_spice)

    rows = conn.execute(
        _SEARCH_SQL,
        {
            "city": city, "open_only": params.open_only, "cuisine": params.cuisine,
            "min_rating": params.min_rating, "max_price": params.max_price,
            "min_spice": intent.min_spice, "max_spice": intent.max_spice,
        },
    ).fetchall()

    by_restaurant: dict[str, tuple[RestaurantInfo, float, list[tuple[int, SearchDish]]]] = {}
    for row in rows:
        dish = Dish(**{k: row[k] for k in Dish.model_fields})
        if dish_block(diet, avoid, dish) is not None:
            continue
        score = match_score(intent.words, row["r_name"], row["r_cuisine"], dish.name)
        if intent.words and score == 0:
            continue
        if row["r_id"] not in by_restaurant:
            lat, lng = delivery_point(profile, row["r_city"])
            km = haversine_km(row["r_lat"], row["r_lng"], lat, lng)
            by_restaurant[row["r_id"]] = (restaurant_info(row), km, [])
        _, km, dishes = by_restaurant[row["r_id"]]
        eta = eta_minutes(km, dish.prep_minutes)
        if params.max_eta_minutes is not None and eta > params.max_eta_minutes:
            continue
        dishes.append((score, SearchDish(**dish.model_dump(), eta_minutes=eta)))

    results: list[SearchRestaurant] = []
    for info, km, dishes in by_restaurant.values():
        if not dishes:
            continue
        # Best matches first, then the best-rated, then the cheapest.
        dishes.sort(key=lambda sd: (-sd[0], -sd[1].rating, sd[1].price, sd[1].id))
        results.append(
            SearchRestaurant(
                **info.model_dump(),
                distance_km=round(km, 2),
                eta_minutes=min(d.eta_minutes for _, d in dishes),
                matched_words=dishes[0][0],
                matching_dish_count=len(dishes),
                dishes=[d for _, d in dishes[:SEARCH_DISHES_PER_RESTAURANT]],
            )
        )
    results.sort(key=lambda r: (-r.matched_words, -r.rating, r.eta_minutes, r.id))
    results = results[: params.limit]
    return SearchResult(
        city=city, applied_diet=diet, applied_allergens=avoid,
        applied_min_spice=intent.min_spice, applied_max_spice=intent.max_spice, query_words=intent.words,
        count=len(results), restaurants=results,
    )


def get_menu(conn: Connection[DictRow], user_id: UUID, restaurant_id: str) -> Menu:
    """Every dish of a restaurant, each flagged safe_for_you / blocked_reason for this user."""
    profile = get_profile(conn, user_id)
    rows = conn.execute(
        f"select {_RESTAURANT_COLS}, {_DISH_COLS} from restaurants r join dishes d on d.restaurant_id = r.id "
        "where r.id = %s order by d.id",
        (restaurant_id.strip().upper(),),
    ).fetchall()
    if not rows:
        raise AppError("NOT_FOUND", f"Restaurant {restaurant_id} not found", status=404)

    avoid = avoid_set(profile.allergens, session_allergens(conn, user_id))
    dishes: list[MenuDish] = []
    for row in rows:
        dish = Dish(**{k: row[k] for k in Dish.model_fields})
        block = dish_block(profile.diet, avoid, dish)
        dishes.append(MenuDish(**dish.model_dump(), safe_for_you=block is None, blocked_reason=block.message if block else None))
    first = rows[0]
    lat, lng = delivery_point(profile, first["r_city"])
    return Menu(
        restaurant=restaurant_info(first),
        distance_km=round(haversine_km(first["r_lat"], first["r_lng"], lat, lng), 2),
        safe_dish_count=sum(d.safe_for_you for d in dishes),
        dishes=dishes,
    )
