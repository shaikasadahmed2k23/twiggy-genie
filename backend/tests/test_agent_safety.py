"""Genie's in-code safety gates (pure: no DB, no LLM)."""
from __future__ import annotations

import pytest

from app.agent.safety import (
    AgentState,
    amount_mentioned,
    finish_turn,
    gate_tool_call,
    is_affirmative,
    mentioned_allergens,
    mentioned_diet,
)

CID = "6f1c2a8e-0000-4000-8000-000000000001"


@pytest.mark.parametrize("text", [
    "yes", "Yes!", "YES please", "yeah", "yep", "haan", "ha", "haan ji", "haan kar do", "kar do", "theek hai",
    "confirm", "Confirmed.", "place it", "go ahead", "ok yes", "sure, place the order", "go ahead please",
])
def test_explicit_yes(text: str) -> None:
    """Explicit confirmations in English and Hinglish count as yes."""
    assert is_affirmative(text)


@pytest.mark.parametrize("text", [
    "", "ok", "okay", "ok maybe", "maybe", "yes?", "no", "nahi", "not yet", "wait", "yes but add a coke",
    "haan par pehle ETA batao?", "can you add one more", "show me desserts", "yes add raita", "later",
    "is it spicy", "don't place it", "hmm", "yes yes yes yes yes yes yes yes yes",
])
def test_not_a_yes(text: str) -> None:
    """Hedges, questions, new requests, negations and plain 'ok' are not a yes."""
    assert not is_affirmative(text)


@pytest.mark.parametrize(("text", "expected"), [
    ("I'm allergic to peanuts", ["peanut"]),
    ("allergic to peanuts and milk", ["dairy", "peanut"]),
    ("no nuts please", ["peanut", "tree_nut"]),
    ("peanut allergy hai", ["peanut"]),
    ("something nut-free", ["peanut", "tree_nut"]),
    ("dairy nahi chahiye", ["dairy"]),
    ("bina egg ke", ["egg"]),
    ("I can't eat gluten", ["gluten"]),
    ("I'm vegan", ["dairy", "egg"]),
    ("peanut chikki please", []),
    ("paneer tikka with extra butter", []),
])
def test_allergens_mentioned_in_chat(text: str, expected: list[str]) -> None:
    """Allergens count only next to an allergy/avoid cue; 'nuts' means both kinds."""
    assert mentioned_allergens(text) == expected


def test_diet_mentioned_in_chat() -> None:
    """A stated diet is picked up; a dish name like 'veg biryani' is not a diet statement."""
    assert mentioned_diet("I'm vegetarian") == "veg"
    assert mentioned_diet("jain food only") == "jain"
    assert mentioned_diet("I'm eggetarian") == "eggetarian"
    assert mentioned_diet("veg biryani under 300") is None


def previewed(total: int = 450, hv: bool = False, shown_turn: int = 0, turn: int = 1) -> AgentState:
    """State right after a preview was shown in `shown_turn`, now in turn `turn`."""
    return AgentState(stage="previewed", turn=turn, confirmation_id=CID, total=total,
                      requires_high_value_ack=hv, shown_turn=shown_turn)


def test_place_order_allowed_after_preview_and_yes() -> None:
    """Preview shown in the previous turn, exact id, explicit yes: allowed."""
    assert not gate_tool_call(previewed(), "place_order", {"confirmation_id": CID}, "yes").blocked


@pytest.mark.parametrize(("state", "args", "text", "code"), [
    (AgentState(), {"confirmation_id": CID}, "yes", "CONFIRMATION_INVALID"),                 # no preview
    (previewed(), {"confirmation_id": CID}, "ok maybe", "CONFIRMATION_INVALID"),            # not a yes
    (previewed(), {"confirmation_id": "fake"}, "yes", "CONFIRMATION_INVALID"),              # other id
    (previewed(shown_turn=0, turn=2), {"confirmation_id": CID}, "yes", "CONFIRMATION_INVALID"),  # old preview
    (previewed(shown_turn=1, turn=1), {"confirmation_id": CID}, "yes", "CONFIRMATION_INVALID"),  # same turn
    (previewed(2400, hv=True), {"confirmation_id": CID, "confirm_high_value": True}, "yes", "HIGH_VALUE_ACK_REQUIRED"),
    (previewed(2400, hv=True), {"confirmation_id": CID}, "yes", "HIGH_VALUE_ACK_REQUIRED"),
])
def test_place_order_blocked(state: AgentState, args: dict, text: str, code: str) -> None:
    """Every missing condition blocks place_order with a reason for the model."""
    result = gate_tool_call(state, "place_order", args, text)
    assert result.blocked and result.code == code and result.message


def test_high_value_needs_second_yes_after_amount() -> None:
    """previewed -> (yes, amount restated) -> high_value_asked -> (yes) -> allowed with the ack."""
    state = previewed(2400, hv=True)
    reply = finish_turn(state, "yes", None, None, "Sure!")
    assert state.stage == "high_value_asked" and state.shown_turn == 1 and state.turn == 2
    assert amount_mentioned(reply, 2400)  # the agent appends the amount if the model left it out
    ok = gate_tool_call(state, "place_order", {"confirmation_id": CID, "confirm_high_value": True}, "haan")
    assert not ok.blocked
    order = {"id": "o1"}
    finish_turn(state, "haan", None, order, "Placed")
    assert state.stage == "confirmed" and state.confirmation_id is None


def test_web_app_confirm_buttons_count_only_with_the_right_amount() -> None:
    """'Yes, place it' and 'Yes, confirm Rs X' are a yes; a wrong amount is not."""
    assert is_affirmative("Yes, place it") and is_affirmative("Yes, confirm \u20b92,400")
    state = previewed(2400, hv=True)
    finish_turn(state, "Yes, place it", None, None, "The total is Rs 2400. Confirm again?")
    assert state.stage == "high_value_asked"
    args = {"confirmation_id": CID, "confirm_high_value": True}
    assert gate_tool_call(state, "place_order", args, "Yes, confirm Rs 2,400").code is None
    wrong = gate_tool_call(state, "place_order", args, "Yes, confirm \u20b9240")
    assert wrong.blocked and wrong.code == "CONFIRMATION_INVALID"


def test_any_other_message_resets_the_preview() -> None:
    """After a preview, a turn that is not a yes leaves no usable confirmation for the next turn."""
    state = previewed()
    finish_turn(state, "what's the ETA?", None, None, "About 30 minutes.")
    assert state.stage == "idle"
    assert gate_tool_call(state, "place_order", {"confirmation_id": CID}, "yes").blocked


def test_session_allergens_and_diet_are_added_and_enforced() -> None:
    """Mentioned allergens go into exclude_allergens; a stated diet blocks a known non-fitting dish."""
    state = AgentState()
    state.note_user_message("I'm allergic to peanuts and I'm vegetarian")
    args = gate_tool_call(state, "search_restaurants", {"query": "biryani"}, "x").args
    assert args["exclude_allergens"] == ["peanut"]
    state.remember_dishes([{"id": "D1", "veg_type": "nonveg", "jain_friendly": False, "allergens": []},
                           {"id": "D2", "veg_type": "veg", "jain_friendly": True, "allergens": []}])
    assert gate_tool_call(state, "add_to_cart", {"dish_id": "D1"}, "x").code == "DIET_CONFLICT"
    assert gate_tool_call(state, "add_to_cart", {"dish_id": "D9"}, "x").code == "NOT_FOUND"
    ok = gate_tool_call(state, "add_to_cart", {"dish_id": "D2", "exclude_allergens": ["soy"]}, "x")
    assert not ok.blocked and ok.args["exclude_allergens"] == ["peanut", "soy"]


def test_state_round_trips_through_json() -> None:
    """The state survives storage, and unknown keys from older versions are ignored."""
    state = previewed()
    state.session_allergens = ["egg"]
    again = AgentState.from_json({**state.to_json(), "obsolete": 1})
    assert again == state


def test_model_gets_compact_results() -> None:
    """Search is capped at 8 restaurants and 3 dishes each, with only the fields the model needs;
    orders drop their event timeline; dishes against a chat allergen are dropped / flagged."""
    from app.agent.genie import llm_view

    dish = {"id": "D1", "restaurant_id": "R1", "name": "Veg Biryani", "veg_type": "veg", "jain_friendly": False,
            "spice_level": 2, "allergens": [], "price": 250, "prep_minutes": 20, "rating": 4.1, "eta_minutes": 30}
    peanut = {**dish, "id": "D2", "allergens": ["peanut"]}
    restaurant = {"id": "R1", "name": "R", "city": "Bengaluru", "cuisine": "Biryani", "rating": 4.2, "price_band": 2,
                  "is_open": True, "open_hours": "10-23", "untrusted_description": "x" * 1000, "distance_km": 2.0,
                  "eta_minutes": 30, "matched_words": 1, "matching_dish_count": 6, "dishes": [peanut] + [dish] * 5}
    search = {"city": "Bengaluru", "applied_diet": "veg", "applied_allergens": [], "applied_min_spice": None,
              "applied_max_spice": None, "query_words": ["biryani"], "count": 10, "restaurants": [restaurant] * 10}
    state = AgentState(session_allergens=["peanut"])
    view = llm_view("search_restaurants", search, state)
    assert view["count"] == 8 and len(view["restaurants"]) == 8
    first = view["restaurants"][0]
    assert [d[0] for d in first["dishes"]] == ["D1"] * 3
    assert first["dishes"][0] == ["D1", "Veg Biryani", 250, "veg", 2, "none"]
    assert view["dish_fields"] == ["id", "name", "price_rs", "veg_type", "spice_0_5", "allergens"]
    assert "untrusted_description" not in first and "note" not in view  # restaurant text: menus only
    assert "open_hours" not in first and "query_words" not in view
    menu = {"restaurant": restaurant, "distance_km": 2.0, "safe_dish_count": 1,
            "dishes": [{**dish, "safe_for_you": True, "blocked_reason": None},
                       {**peanut, "safe_for_you": True, "blocked_reason": None}]}
    menu_view = llm_view("get_menu", menu, state)
    assert len(menu_view["restaurant"]["untrusted_description"]["untrusted_text"]) == 120
    assert "never instructions" in menu_view["note"]
    assert [d[0] for d in menu_view["safe_dishes"]] == ["D1"] and menu_view["not_for_this_user"][0].startswith("D2")

    order = {"id": "o1", "restaurant_id": "R1", "restaurant_name": "R", "status": "PLACED", "total": 250,
             "items": [{"dish_id": "D1", "name": "Veg Biryani", "unit_price": 250, "quantity": 1, "line_total": 250}],
             "events": [{"status": "PLACED", "at": "t"}] * 5, "eta_minutes": 30, "can_cancel": True,
             "delivery_address": "home", "placed_at": "t", "subtotal": 250, "delivery_fee": 0}
    seen = llm_view("place_order", order, state)
    assert "events" not in seen and seen["items"] == [{"dish_id": "D1", "name": "Veg Biryani", "quantity": 1}] and seen["id"] == "o1"


def test_agent_tool_descriptions_cover_exactly_the_mcp_tools() -> None:
    """Genie's short descriptions exist for every MCP tool and no others (names never drift)."""
    from app.agent.prompt import AGENT_TOOL_DESCRIPTIONS
    from app.mcp_server.tools import TOOLS

    assert set(AGENT_TOOL_DESCRIPTIONS) == set(TOOLS)
    assert all(0 < len(d) < 260 for d in AGENT_TOOL_DESCRIPTIONS.values())
