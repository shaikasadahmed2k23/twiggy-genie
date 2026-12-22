"""Pure unit tests for diet/allergen guardrails and ETA (no DB)."""
from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.services.eta import eta_minutes, haversine_km
from app.services.guardrails import allergen_conflicts, diet_allows, dish_block


@dataclass
class D:
    """Minimal dish for guardrail tests."""

    veg_type: str
    jain_friendly: bool = False
    allergens: list[str] = field(default_factory=list)


VEG_JAIN = D("veg", True)
VEG_PLAIN = D("veg", False)
EGG = D("egg", False, ["egg"])
NONVEG = D("nonveg", False)

# Full diet x dish-kind matrix: (diet, dish, allowed)
MATRIX = [
    ("jain", VEG_JAIN, True), ("jain", VEG_PLAIN, False), ("jain", EGG, False), ("jain", NONVEG, False),
    ("veg", VEG_JAIN, True), ("veg", VEG_PLAIN, True), ("veg", EGG, False), ("veg", NONVEG, False),
    ("eggetarian", VEG_JAIN, True), ("eggetarian", VEG_PLAIN, True), ("eggetarian", EGG, True), ("eggetarian", NONVEG, False),
    ("nonveg", VEG_JAIN, True), ("nonveg", VEG_PLAIN, True), ("nonveg", EGG, True), ("nonveg", NONVEG, True),
]


@pytest.mark.parametrize(("diet", "dish", "allowed"), MATRIX)
def test_diet_matrix(diet: str, dish: D, allowed: bool) -> None:
    """Every diet against every kind of dish."""
    assert diet_allows(diet, dish) is allowed  # type: ignore[arg-type]


def test_jain_needs_jain_friendly_true_not_just_truthy() -> None:
    """jain_friendly must be exactly True (a stray string must not pass)."""
    assert diet_allows("jain", D("veg", "yes")) is False  # type: ignore[arg-type]


def test_unknown_diet_fails_closed() -> None:
    """An unexpected diet raises instead of allowing everything."""
    with pytest.raises(ValueError):
        diet_allows("vegan", VEG_PLAIN)  # type: ignore[arg-type]


def test_allergen_conflicts() -> None:
    """Intersection is case-insensitive, sorted, and empty when safe."""
    dish = D("veg", allergens=["Peanut", "dairy", "gluten"])
    assert allergen_conflicts(["dairy", "PEANUT"], dish) == ["dairy", "peanut"]
    assert allergen_conflicts(["soy"], dish) == []
    assert allergen_conflicts([], dish) == []


def test_dish_block_reports_allergen_before_diet() -> None:
    """When both rules fail, the more dangerous one (allergen) is reported."""
    b = dish_block("veg", ["egg"], EGG)
    assert b is not None and b.code == "ALLERGEN_CONFLICT" and "egg" in b.message
    d = dish_block("veg", [], NONVEG)
    assert d is not None and d.code == "DIET_CONFLICT"
    j = dish_block("jain", [], VEG_PLAIN)
    assert j is not None and j.code == "DIET_CONFLICT" and "Jain" in j.message
    assert dish_block("nonveg", ["soy"], NONVEG) is None


def test_haversine_known_distance() -> None:
    """Bengaluru MG Road to Koramangala is about 4.5 km; same point is 0."""
    km = haversine_km(12.9756, 77.6066, 12.9352, 77.6245)
    assert 4.3 < km < 5.0
    assert haversine_km(12.97, 77.59, 12.97, 77.59) == 0


def test_eta_formula() -> None:
    """ceil(km x 3 + 5 + max prep)."""
    assert eta_minutes(0, 20) == 25
    assert eta_minutes(2.0, 15) == 26          # 6 + 5 + 15
    assert eta_minutes(2.1, 15) == 27          # 6.3 + 5 + 15 = 26.3 -> 27
    with pytest.raises(ValueError):
        eta_minutes(-1, 10)
