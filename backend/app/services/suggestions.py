"""Starter prompts for an empty chat, built from what the user can actually order: dishes at open
restaurants in their city that are safe for their diet and allergens. Nothing is hard-coded, so a
Hyderabad user is offered biryani and a Bengaluru user is not."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from pydantic import BaseModel, Field

from app.models import Diet
from app.services.cart import avoid_set, session_allergens
from app.services.guardrails import dish_block
from app.services.users import get_profile

SUGGESTION_COUNT = 4
SPICY_MIN = 3


class Suggestion(BaseModel):
    """One starter prompt."""

    text: str = Field(description="Send as the user's message")
    kind: str = Field(description="dish | spicy | cuisine | sharing")


class Suggestions(BaseModel):
    """GET /api/suggestions output."""

    city: str
    suggestions: list[Suggestion]


@dataclass(frozen=True)
class SafeDish:
    """The dish facts the suggestions need."""

    name: str
    price: int
    spice_level: int
    cuisine: str
    rating: float


@dataclass(frozen=True)
class _Facts:
    """DishFacts for the guardrails."""

    veg_type: str
    jain_friendly: bool
    allergens: list[str]


def base_name(name: str) -> str:
    """'Veg Dum Biryani (Special)' -> 'Veg Dum Biryani'."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name).strip()


def round_up(amount: float, step: int) -> int:
    """Round a price up to a friendly step (₹250 -> 300 with step 100)."""
    return int(math.ceil(amount / step) * step)


def family(name: str) -> str:
    """The dish family: the head word of the base name ('Veg Dum Biryani (Large)' -> 'biryani')."""
    words = base_name(name).split()
    return words[-1].lower() if words else name.lower()


def build_suggestions(dishes: list[SafeDish], diet: Diet, budget: int) -> list[Suggestion]:
    """Up to 4 prompts from safe dishes: the biggest dish family (its most common name, with a
    price), a Hinglish spicy one, the best other cuisine, and a dish from another family for two.
    Pure (unit-tested); [] when nothing is orderable."""
    if not dishes:
        return []
    out: list[Suggestion] = []
    families = Counter(family(d.name) for d in dishes)
    ranked = [f for f, _ in families.most_common()]

    def lead(fam: str) -> tuple[str, list[SafeDish]]:
        """The most common full name in a family, and that family's dishes."""
        members = [d for d in dishes if family(d.name) == fam]
        return Counter(base_name(d.name) for d in members).most_common(1)[0][0], members

    top_name, top_members = lead(ranked[0])
    prices = sorted(d.price for d in top_members)
    out.append(Suggestion(text=f"{top_name} under ₹{round_up(prices[len(prices) // 2], 50)}", kind="dish"))

    veg_word = " veg" if diet in ("veg", "jain") else ""
    spicy = sorted(d.price for d in dishes if d.spice_level >= SPICY_MIN and d.price <= budget)
    if spicy:
        out.append(Suggestion(text=f"kuch spicy{veg_word}, {round_up(spicy[len(spicy) // 4], 100)} ke andar", kind="spicy"))
    else:
        cheap = sorted(d.price for d in dishes)
        out.append(Suggestion(text=f"kuch halka sa{veg_word}, {round_up(cheap[len(cheap) // 4], 100)} ke andar", kind="spicy"))

    top_cuisines = {d.cuisine for d in top_members}
    by_cuisine: dict[str, list[float]] = {}
    for d in dishes:
        by_cuisine.setdefault(d.cuisine, []).append(d.rating)
    others = [c for c in by_cuisine if c not in top_cuisines] or list(by_cuisine)
    cuisine = max(others, key=lambda c: (len(by_cuisine[c]), sum(by_cuisine[c]) / len(by_cuisine[c])))
    out.append(Suggestion(text=f"Best {cuisine} near me", kind="cuisine"))

    used = top_cuisines | {cuisine}
    second = next((f for f in ranked[1:] if all(d.cuisine not in used for d in dishes if family(d.name) == f)), None)
    second = second or (ranked[1] if len(ranked) > 1 else None)
    if second:
        out.append(Suggestion(text=f"{lead(second)[0]} for two", kind="sharing"))
    return out[:SUGGESTION_COUNT]


def suggestions_for(conn: Connection[DictRow], user_id: UUID) -> Suggestions:
    """Suggestions for the caller, from open restaurants in their city, safe for them."""
    profile = get_profile(conn, user_id)
    avoid = avoid_set(profile.allergens, session_allergens(conn, user_id))
    rows = conn.execute(
        """
        select d.name, d.price, d.spice_level, d.veg_type, d.jain_friendly, d.allergens, d.rating, r.cuisine
        from dishes d join restaurants r on r.id = d.restaurant_id
        where r.city = %s and r.is_open
        """,
        (profile.city,),
    ).fetchall()

    safe = [
        SafeDish(r["name"], r["price"], r["spice_level"], r["cuisine"], float(r["rating"]))
        for r in rows
        if dish_block(profile.diet, avoid, _Facts(r["veg_type"], r["jain_friendly"], list(r["allergens"]))) is None
    ]
    return Suggestions(city=profile.city, suggestions=build_suggestions(safe, profile.diet, profile.default_budget))
