"""Restaurant search and menus. The profile's diet + allergens are always applied, server-side.

Filtering by diet/allergen is done in Python with the guardrail functions (not re-implemented in
SQL), so there is exactly one definition of "safe". A city has ~20 restaurants x 25 dishes, so
fetching its dishes in one query and filtering in memory is cheap.
"""
from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.config import SEARCH_DISHES_PER_RESTAURANT
from app.errors import AppError
from app.models import Dish, Menu, MenuDish, RestaurantInfo, SearchDish, SearchParams, SearchRestaurant, SearchResult
from app.services.eta import eta_minutes, haversine_km
from app.services.guardrails import dish_block
from app.services.users import delivery_point, get_profile, normalize_allergens, normalize_city

_STOPWORDS = frozenset({"a", "an", "the", "and", "or", "with", "in", "near", "me", "some", "for", "of", "to", "i", "want"})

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


def query_tokens(query: str | None) -> list[str]:
    """Lower-cased search words, minus filler words."""
    if not query:
        return []
    return [w for w in re.findall(r"[a-z0-9]+", query.lower()) if w not in _STOPWORDS]


def matches_query(tokens: list[str], restaurant_name: str, cuisine: str, dish_name: str) -> bool:
    """True if every token appears in the restaurant name, cuisine or dish name."""
    haystack = f"{restaurant_name} {cuisine} {dish_name}".lower()
    return all(t in haystack for t in tokens)


def restaurant_info(row: dict[str, Any]) -> RestaurantInfo:
    """Build RestaurantInfo from r_-prefixed columns. description -> untrusted_description."""
    return RestaurantInfo(
        id=row["r_id"], name=row["r_name"], city=row["r_city"], cuisine=row["r_cuisine"],
        rating=row["r_rating"], price_band=row["r_price_band"], is_open=row["r_is_open"],
        open_hours=row["r_open_hours"], untrusted_description=row["r_description"],
    )


def search_restaurants(conn: Connection[DictRow], user_id: UUID, params: SearchParams) -> SearchResult:
    """Restaurants in a city with dishes this user can safely eat that match the filters."""
    profile = get_profile(conn, user_id)
    city = normalize_city(params.city) if params.city else profile.city
    avoid = sorted(set(profile.allergens) | set(normalize_allergens(params.exclude_allergens)))
    tokens = query_tokens(params.query)

    rows = conn.execute(
        _SEARCH_SQL,
        {
            "city": city, "open_only": params.open_only, "cuisine": params.cuisine,
            "min_rating": params.min_rating, "max_price": params.max_price,
            "min_spice": params.min_spice, "max_spice": params.max_spice,
        },
    ).fetchall()

    by_restaurant: dict[str, tuple[RestaurantInfo, float, list[SearchDish]]] = {}
    for row in rows:
        dish = Dish(**{k: row[k] for k in Dish.model_fields})
        if dish_block(profile.diet, avoid, dish) is not None:
            continue
        if tokens and not matches_query(tokens, row["r_name"], row["r_cuisine"], dish.name):
            continue
        if row["r_id"] not in by_restaurant:
            lat, lng = delivery_point(profile, row["r_city"])
            km = haversine_km(row["r_lat"], row["r_lng"], lat, lng)
            by_restaurant[row["r_id"]] = (restaurant_info(row), km, [])
        _, km, dishes = by_restaurant[row["r_id"]]
        eta = eta_minutes(km, dish.prep_minutes)
        if params.max_eta_minutes is not None and eta > params.max_eta_minutes:
            continue
        dishes.append(SearchDish(**dish.model_dump(), eta_minutes=eta))

    results: list[SearchRestaurant] = []
    for info, km, dishes in by_restaurant.values():
        if not dishes:
            continue
        dishes.sort(key=lambda d: (-d.rating, d.price, d.id))
        results.append(
            SearchRestaurant(
                **info.model_dump(),
                distance_km=round(km, 2),
                eta_minutes=min(d.eta_minutes for d in dishes),
                matching_dish_count=len(dishes),
                dishes=dishes[:SEARCH_DISHES_PER_RESTAURANT],
            )
        )
    results.sort(key=lambda r: (-r.rating, r.eta_minutes, r.id))
    results = results[: params.limit]
    return SearchResult(
        city=city, applied_diet=profile.diet, applied_allergens=avoid, count=len(results), restaurants=results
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

    dishes: list[MenuDish] = []
    for row in rows:
        dish = Dish(**{k: row[k] for k in Dish.model_fields})
        block = dish_block(profile.diet, profile.allergens, dish)
        dishes.append(MenuDish(**dish.model_dump(), safe_for_you=block is None, blocked_reason=block.message if block else None))
    first = rows[0]
    lat, lng = delivery_point(profile, first["r_city"])
    return Menu(
        restaurant=restaurant_info(first),
        distance_km=round(haversine_km(first["r_lat"], first["r_lng"], lat, lng), 2),
        safe_dish_count=sum(d.safe_for_you for d in dishes),
        dishes=dishes,
    )
