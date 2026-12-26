"""Diet and allergen guardrails. Pure functions: no DB, no I/O, no LLM. Unit-tested in isolation.

Every place that lets a dish reach a user (search, menu flags, add_to_cart, preview, place)
goes through these functions, so the rules exist in exactly one place.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from app.models import Diet

VegType = Literal["veg", "egg", "nonveg"]


class DishFacts(Protocol):
    """The dish fields the guardrails look at (satisfied by the Dish model)."""

    @property
    def veg_type(self) -> str: ...
    @property
    def jain_friendly(self) -> bool: ...
    @property
    def allergens(self) -> Sequence[str]: ...


@dataclass(frozen=True)
class Block:
    """Why a dish is not allowed for this user: a stable code plus a human message."""

    code: Literal["ALLERGEN_CONFLICT", "DIET_CONFLICT", "BUDGET_EXCEEDED"]
    message: str


def diet_allows(diet: Diet, dish: DishFacts) -> bool:
    """True if the dish fits the diet. Unknown diets raise (fail closed, never fail open).

    jain = veg AND jain_friendly; veg = veg; eggetarian = veg or egg; nonveg = anything.
    """
    if diet == "jain":
        return dish.veg_type == "veg" and dish.jain_friendly is True
    if diet == "veg":
        return dish.veg_type == "veg"
    if diet == "eggetarian":
        return dish.veg_type in ("veg", "egg")
    if diet == "nonveg":
        return True
    raise ValueError(f"unknown diet: {diet!r}")


DIET_RANK: dict[str, int] = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


def stricter_diet(a: Diet | None, b: Diet | None) -> Diet | None:
    """The stricter of two diets (None = nothing stated). A stated diet can only narrow, never widen."""
    if a is None or b is None:
        return a or b
    return a if DIET_RANK[a] >= DIET_RANK[b] else b


def allergen_conflicts(user_allergens: Iterable[str], dish: DishFacts) -> list[str]:
    """Allergens the dish contains that the user must avoid (sorted; empty list = safe)."""
    avoid = {a.strip().lower() for a in user_allergens}
    return sorted(avoid & {a.strip().lower() for a in dish.allergens})


def dish_block(diet: Diet, user_allergens: Iterable[str], dish: DishFacts) -> Block | None:
    """None if the dish is safe for this user, else the reason. Allergens are checked first."""
    conflicts = allergen_conflicts(user_allergens, dish)
    if conflicts:
        return Block("ALLERGEN_CONFLICT", f"contains {', '.join(conflicts)}")
    if not diet_allows(diet, dish):
        what = {"veg": "vegetarian", "egg": "contains egg", "nonveg": "non-vegetarian"}.get(dish.veg_type, dish.veg_type)
        if diet == "jain" and dish.veg_type == "veg":
            what = "not Jain-friendly"
        return Block("DIET_CONFLICT", f"{what}; your diet is {diet}")
    return None


def spending_limit(budget: int, max_total: int | None) -> int:
    """The limit an order is checked against: the profile budget, or a lower limit the user stated."""
    return budget if max_total is None else min(budget, max_total)


def over_limit_block(total: int, budget: int, max_total: int | None, confirmed: bool) -> Block | None:
    """BUDGET_EXCEEDED if the total is above the limit and the user has not said yes to that total."""
    limit = spending_limit(budget, max_total)
    if total <= limit or confirmed:
        return None
    which = "the limit you gave" if max_total is not None and max_total < budget else "your budget"
    return Block("BUDGET_EXCEEDED", f"Total Rs {total} is above {which} of Rs {limit}. Ask the user "
                 f"\"Go ahead at Rs {total}?\" and only after their yes call place_order with confirm_over_limit=true")
