"""Starter prompts for an empty chat, built from what the user can actually order: dishes at open
restaurants in their city that are safe for their diet and allergens. Nothing is hard-coded, so a
Hyderabad user is offered biryani and a Bengaluru user is not.

Time-aware: "open" means is_open AND inside open_hours at the current India time (a range like
18:00-02:00 runs past midnight), and the first prompt fits the time of day (breakfast, lunch,
evening snack, dinner, late night)."""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow
from pydantic import BaseModel, Field

from app import clock
from app.models import Diet
from app.services.cart import avoid_set, session_allergens
from app.services.guardrails import dish_block
from app.services.users import get_profile

SUGGESTION_COUNT = 4
SPICY_MIN = 3
IST = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no daylight saving time

Period = Literal["breakfast", "lunch", "snacks", "dinner", "late_night"]
# (start hour, period), in order; before 06:00 is late night.
_PERIODS: tuple[tuple[int, Period], ...] = ((6, "breakfast"), (11, "lunch"), (15, "snacks"), (19, "dinner"), (23, "late_night"))
PERIOD_LABEL: dict[Period, str] = {
    "breakfast": "breakfast", "lunch": "lunch", "snacks": "an evening snack", "dinner": "dinner",
    "late_night": "a late-night bite",
}
# Dish families (head word of the name) that suit each time of day, best first.
PERIOD_FAMILIES: dict[Period, tuple[str, ...]] = {
    "breakfast": ("dosa", "upma", "vada", "paratha", "poha", "idli", "puri", "khichdi", "sambar"),
    "lunch": ("thali", "biryani", "rice", "curry", "khichdi", "bowl"),
    "snacks": ("chaat", "pav", "dabeli", "roll", "bhaji", "vada", "puri", "manchurian", "fry"),
    "dinner": ("biryani", "curry", "paneer", "makhani", "masala", "josh", "chicken", "noodles", "thali"),
    "late_night": ("biryani", "roll", "noodles", "brownie", "jamun", "rice"),
}


class Suggestion(BaseModel):
    """One starter prompt."""

    text: str = Field(description="Send as the user's message")
    kind: str = Field(description="dish | spicy | cuisine | sharing")


class Suggestions(BaseModel):
    """GET /api/suggestions output."""

    city: str
    period: str = Field("lunch", description="Time of day in India: breakfast, lunch, snacks, dinner, late_night")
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


def ist_now(now: datetime | None = None) -> datetime:
    """The current time in India."""
    return (now or clock.now()).astimezone(IST)


def meal_period(t: time) -> Period:
    """Time of day as a meal: breakfast 06-11, lunch 11-15, snacks 15-19, dinner 19-23, late night."""
    period: Period = "late_night"
    for start, name in _PERIODS:
        if t.hour >= start:
            period = name
    return period


def _hhmm(value: str) -> time | None:
    """'18:00' -> time(18, 0); None if malformed."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value)
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59:
        return None
    return time(int(m.group(1)) % 24, int(m.group(2)))


def open_at(open_hours: str, t: time) -> bool:
    """Whether a restaurant with these hours ('10:00-23:00', '18:00-02:00') is open at t. A range
    whose end is before its start runs past midnight. Malformed hours count as open (is_open, the
    source of truth, is checked as well)."""
    start_s, sep, end_s = (open_hours or "").partition("-")
    start, end = _hhmm(start_s), _hhmm(end_s)
    if not sep or start is None or end is None or start == end:
        return True
    if start < end:
        return start <= t < end
    return t >= start or t < end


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


def build_suggestions(dishes: list[SafeDish], diet: Diet, budget: int, period: Period | None = None) -> list[Suggestion]:
    """Up to 4 prompts from safe dishes: the biggest dish family (its most common name, with a
    price; with a period, the biggest family that suits that time of day, "for dinner"), a
    Hinglish spicy one, the best other cuisine, and a dish from another family for two.
    Pure (unit-tested); [] when nothing is orderable."""
    if not dishes:
        return []
    out: list[Suggestion] = []
    families = Counter(family(d.name) for d in dishes)
    ranked = [f for f, _ in families.most_common()]
    if period is not None:
        fitting = [f for f in ranked if f in PERIOD_FAMILIES[period]]
        if fitting:
            ranked.remove(fitting[0])
            ranked.insert(0, fitting[0])

    def lead(fam: str) -> tuple[str, list[SafeDish]]:
        """The most common full name in a family, and that family's dishes."""
        members = [d for d in dishes if family(d.name) == fam]
        return Counter(base_name(d.name) for d in members).most_common(1)[0][0], members

    top_name, top_members = lead(ranked[0])
    prices = sorted(d.price for d in top_members)
    when = f" for {PERIOD_LABEL[period]}" if period else ""
    out.append(Suggestion(text=f"{top_name}{when} under ₹{round_up(prices[len(prices) // 2], 50)}", kind="dish"))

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


def suggestions_for(conn: Connection[DictRow], user_id: UUID, now: datetime | None = None) -> Suggestions:
    """Suggestions for the caller, from restaurants in their city open right now (India time),
    safe for them, fitting the time of day."""
    profile = get_profile(conn, user_id)
    avoid = avoid_set(profile.allergens, session_allergens(conn, user_id))
    local = ist_now(now)
    rows = conn.execute(
        """
        select d.name, d.price, d.spice_level, d.veg_type, d.jain_friendly, d.allergens, d.rating, r.cuisine,
               r.open_hours
        from dishes d join restaurants r on r.id = d.restaurant_id
        where r.city = %s and r.is_open
        """,
        (profile.city,),
    ).fetchall()

    safe = [
        SafeDish(r["name"], r["price"], r["spice_level"], r["cuisine"], float(r["rating"]))
        for r in rows
        if open_at(r["open_hours"], local.time())
        and dish_block(profile.diet, avoid, _Facts(r["veg_type"], r["jain_friendly"], list(r["allergens"]))) is None
    ]
    period = meal_period(local.time())
    return Suggestions(city=profile.city, period=period,
                       suggestions=build_suggestions(safe, profile.diet, profile.default_budget, period))
