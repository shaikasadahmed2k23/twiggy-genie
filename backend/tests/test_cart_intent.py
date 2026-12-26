"""Live QA bugs, fixed in code: a dish already in the cart is not added again ("pick the cheapest" made
it 2), a cart from another restaurant is only replaced after the user's yes to "Replace it?", "find me X"
shows options before anything is added, a limit said earlier marks the preview over_limit, and opening
hours are read in India time (display only)."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app.agent.safety import (
    AgentState,
    asks_for_more,
    asks_to_find,
    confirms_replace,
    delegates_choice,
    finish_turn,
    gate_tool_call,
    is_affirmative,
    names_dish,
    replace_question,
)
from app.services.hours import hours_status, open_at
from fastapi.testclient import TestClient

from tests.conftest import bearer, dish_where, new_eval_token
from tests.test_agent import ScriptedLLM, agent_http, conv_id, new_user, of, turn  # noqa: F401

# ---------- pure ----------


@pytest.mark.parametrize("text", ["one more", "add another", "2 plates", "aur ek", "ek aur dena", "make it 3", "x2",
                                  "extra raita too", "do plates"])
def test_asks_for_more(text: str) -> None:
    """Asking for more of a dish."""
    assert asks_for_more(text)


@pytest.mark.parametrize("text", ["pick the cheapest", "you pick", "yes", "show me the order", "add it", "do it"])
def test_not_asking_for_more(text: str) -> None:
    """Choosing or confirming is not asking for more."""
    assert not asks_for_more(text)


def test_choice_and_find_words() -> None:
    """"you pick" / "cheapest" delegate; "find me" / "suggest" ask for options."""
    assert delegates_choice("pick the cheapest") and delegates_choice("you pick the best option for me")
    assert delegates_choice("koi bhi chalega") and not delegates_choice("find me veg biryani")
    assert asks_to_find("find me veg biryani under 300") and asks_to_find("suggest something spicy")
    assert asks_to_find("biryani dikhao") and not asks_to_find("add Paneer Biryani and show me the order")


def test_names_dish() -> None:
    """A dish is named by its id or every word of its name (size in brackets ignored)."""
    assert names_dish("find me paneer biryani", "D0042", "Paneer Biryani (Special)")
    assert names_dish("add d0042", "D0042", None)
    assert not names_dish("find me biryani", "D0042", "Paneer Biryani (Special)")


def test_replace_yes() -> None:
    """"Replace it?" is answered by a plain yes; hedges and questions are not a yes."""
    for text in ("yes", "yes replace it", "replace it", "haan replace karo", "ok go ahead"):
        assert confirms_replace(text), text
    for text in ("no", "don't replace", "replace? what is in it", "wait"):
        assert not confirms_replace(text), text
    assert not is_affirmative("replace it")  # only for this question, never an order yes


def test_replace_question_from_server_message() -> None:
    """The question is built from the server's CART_RESTAURANT_CONFLICT message."""
    msg = ("Your cart has Veg Biryani x2 from Biryani Hub 70. Masala Dosa is from Dosa Darbar 58, and a cart "
           "holds one restaurant. Ask the user ...")
    assert replace_question(msg) == "Your cart has Veg Biryani x2 from Biryani Hub 70. Replace it?"
    assert replace_question("something else") is None


def _state_with_cart() -> AgentState:
    """D0001 x1 in the cart, D0002 seen in search."""
    state = AgentState(turn=3, cart={"D0001": 1})
    state.dishes = {"D0001": {"name": "Veg Thali", "veg_type": "veg", "jain_friendly": False, "allergens": []},
                    "D0002": {"name": "Paneer Biryani (Special)", "veg_type": "veg", "jain_friendly": False,
                              "allergens": []}}
    return state


def test_dish_already_in_cart_is_not_added_again() -> None:
    """The model re-adding a cart dish becomes mode='set' with its quantity, unless the user asked for more."""
    state = _state_with_cart()
    args = gate_tool_call(state, "add_to_cart", {"dish_id": "D0001", "quantity": 1}, "pick the cheapest").args
    assert args["mode"] == "set" and args["quantity"] == 1
    args = gate_tool_call(state, "add_to_cart", {"dish_id": "D0001", "quantity": 1}, "one more please").args
    assert args.get("mode", "add") == "add" and args["quantity"] == 1
    removed = gate_tool_call(state, "add_to_cart", {"dish_id": "D0001", "quantity": 0, "mode": "set"}, "remove it")
    assert not removed.blocked and removed.args["quantity"] == 0


def test_replace_cart_only_after_yes_to_the_question() -> None:
    """replace_cart from the model is dropped; after "Replace it?" and a yes the agent sets it."""
    state = _state_with_cart()
    args = gate_tool_call(state, "add_to_cart", {"dish_id": "D0002", "replace_cart": True}, "add D0002").args
    assert args["replace_cart"] is False
    q = "Your cart has Veg Thali from A. Replace it?"
    reply = finish_turn(state, "add D0002", None, None, "That is from another restaurant.", q)
    assert reply.endswith(q) and state.replace_asked_turn == 3
    assert gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "yes").args["replace_cart"] is True
    state.turn += 1  # a later turn: the yes no longer answers the question
    assert gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "yes").args["replace_cart"] is False


def test_find_me_shows_options_first() -> None:
    """After "find me X" nothing is added unless the user named the dish or said "you pick"."""
    state = _state_with_cart()
    blocked = gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "find me biryani under 300")
    assert blocked.blocked and blocked.code == "CHOICE_REQUIRED" and "top 3" in (blocked.message or "")
    assert not gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "find me paneer biryani").blocked
    assert not gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "find me biryani, you pick").blocked
    assert not gate_tool_call(state, "add_to_cart", {"dish_id": "D0002"}, "the second one").blocked


# ---------- hours in India time ----------


def test_hours_are_read_in_india_time() -> None:
    """2:46 AM IST is 21:16 UTC: a 10:00-23:00 place is closed by its hours, and says when it opens."""
    at = datetime(2026, 12, 26, 21, 16, tzinfo=UTC)  # 02:46 IST on the 27th
    status = hours_status("10:00-23:00", at)
    assert not status.open_now and status.note == "opens at 10:00"
    assert hours_status("18:00-03:00", at).open_now  # runs past midnight
    late = hours_status("10:00-23:00", datetime(2026, 12, 26, 17, 0, tzinfo=UTC))  # 22:30 IST
    assert late.open_now and late.note == "closes soon, at 23:00"
    assert hours_status("10:00-23:00", datetime(2026, 12, 26, 8, 0, tzinfo=UTC)).note is None  # 13:30 IST
    assert open_at("garbage", at.time())  # malformed: is_open decides


def test_search_shows_hours_but_still_orders_at_night(
    client: TestClient, db_conn: Connection[DictRow], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At 2:46 AM IST search marks day-time places open_now=false with "opens at", and they can still
    take an order (only the dataset's is_open blocks ordering)."""
    from app import clock

    monkeypatch.setattr(clock, "now", lambda: datetime(2026, 12, 26, 21, 16, tzinfo=UTC))
    tok = new_eval_token(client, diet="nonveg")
    restaurants = client.get("/api/restaurants", params={"query": "biryani"}, headers=bearer(tok)).json()["restaurants"]
    shut = [x for x in restaurants if not x["open_now"]]
    assert shut and all(x["hours_note"].startswith("opens at") and x["is_open"] for x in shut)
    added = client.post("/api/cart/items", json={"dish_id": shut[0]["dishes"][0]["id"]}, headers=bearer(tok))
    assert added.status_code == 200, added.text


# ---------- Genie end to end (scripted model, test DB) ----------


def _veg(db_conn: Connection[DictRow], cond: str) -> str:
    """A Bengaluru veg dish without allergens at an open restaurant, matching cond."""
    return dish_where(db_conn, f"r.city = 'Bengaluru' and r.is_open and d.veg_type = 'veg' and d.allergens = '{{}}' and {cond}")


def _text(events: list[Any]) -> str:
    """The reply text of a turn."""
    return "".join(d["text"] for d in of(events, "text_delta"))




@pytest.mark.anyio
@pytest.mark.slow
async def test_pick_the_cheapest_does_not_double_the_dish(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:  # noqa: F811
    """The QA transcript: the dish is in the cart, "pick the cheapest", the model adds it again; qty stays 1."""
    user = await new_user(agent_http, db_conn, budget=2000)
    dish = _veg(db_conn, "d.price < 300")
    llm = ScriptedLLM(
        [("search_restaurants", {"query": "veg"}), ("add_to_cart", {"dish_id": dish}), ("preview_order", {})],
        "Here is your order. Shall I place it?",
        [("add_to_cart", {"dish_id": dish}), ("preview_order", {})], "Here it is. Shall I place it?",
    )
    events = await turn(user, None, "you pick a veg dish for me", llm)
    cid = conv_id(events)
    events = await turn(user, cid, "pick the cheapest", llm)
    start = [s for s in of(events, "tool_start") if s["name"] == "add_to_cart"][0]
    assert start["args"]["mode"] == "set" and start["args"]["quantity"] == 1
    assert of(events, "cart")[-1]["items"][0]["quantity"] == 1
    assert of(events, "preview")[0]["items"][0]["quantity"] == 1


@pytest.mark.anyio
@pytest.mark.slow
async def test_other_restaurant_asks_before_replacing(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:  # noqa: F811
    """The model sends replace_cart=true on its own: refused, cart kept, Genie asks "Replace it?";
    after the user's yes the agent sets replace_cart and the cart holds the new dish."""
    user = await new_user(agent_http, db_conn)
    a = dish_where(db_conn, "r.is_open and r.id = 'R001'")
    b = dish_where(db_conn, "r.is_open and r.id = 'R002'")
    llm = ScriptedLLM(
        [("add_to_cart", {"dish_id": a})], "Added.",
        [("add_to_cart", {"dish_id": b, "replace_cart": True})], "That dish is from another restaurant.",
        [("add_to_cart", {"dish_id": b})], "Done, your cart now has it.",
    )
    events = await turn(user, None, f"add {a}", llm)
    cid = conv_id(events)
    events = await turn(user, cid, f"add {b}", llm)
    end = [e for e in of(events, "tool_end") if e["name"] == "add_to_cart"][0]
    assert end["error_code"] == "CART_RESTAURANT_CONFLICT"
    assert _text(events).rstrip().endswith("Replace it?") and "Your cart has" in _text(events)
    events = await turn(user, cid, "yes", llm)
    start = [s for s in of(events, "tool_start") if s["name"] == "add_to_cart"][0]
    assert start["args"]["replace_cart"] is True
    assert [i["dish_id"] for i in of(events, "cart")[-1]["items"]] == [b]


@pytest.mark.anyio
@pytest.mark.slow
async def test_find_me_lists_options_then_limit_marks_the_preview(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow],  # noqa: F811
) -> None:
    """"find me veg ... under 300": the model's add is blocked (choose first). "pick the cheapest" then
    adds; a total above 300 comes back over_limit with limit 300, and the reply says so."""
    user = await new_user(agent_http, db_conn, budget=2000)
    dish = _veg(db_conn, "d.price between 301 and 600")
    llm = ScriptedLLM(
        [("search_restaurants", {"query": "veg"}), ("add_to_cart", {"dish_id": dish})],
        "Here are three options: ... Which one?",
        [("add_to_cart", {"dish_id": dish}), ("preview_order", {})], "Here is your order. Shall I place it?",
    )
    events = await turn(user, None, "find me something veg under 300", llm)
    cid = conv_id(events)
    end = [e for e in of(events, "tool_end") if e["name"] == "add_to_cart"][0]
    assert end["blocked"] and end["error_code"] == "CHOICE_REQUIRED" and not of(events, "cart")
    events = await turn(user, cid, "pick the cheapest", llm)
    preview = of(events, "preview")[0]
    assert preview["max_total"] == 300 and preview["over_limit"] is True and preview["limit"] == 300
    assert f"above the Rs 300 limit you gave. Go ahead at Rs {preview['total']}?" in _text(events)
