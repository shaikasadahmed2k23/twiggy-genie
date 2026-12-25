"""Allergens and diet said in the chat are enforced at preview and place time (the Day 5 production bug).

Bug: "I'm allergic to peanuts. Add Peanut Chikki." got a text-only refusal (no tool call), so the
server never learned about the allergy; "ok preview my order" then previewed the Peanut Chikki
already in the cart and offered "Yes, place it". Fixed at both layers, and tested at both:
- server: view_cart / preview_order / place_order take exclude_allergens and diet (MCP and REST);
- agent: whatever the model sends, the chat's allergens and diet are injected, and declared with
  one view_cart when the model made no call that carried them.
The fake model below never passes exclude_allergens or diet.
"""
from __future__ import annotations

from uuid import UUID

import httpx2
from psycopg import Connection
from psycopg.rows import DictRow

from tests.conftest import bearer, dish_where, eval_token, mcp_session
from tests.test_agent import ScriptedLLM, agent_http, conv_id, of, order_count, shown_cid, turn  # noqa: F401
from tests.test_mcp import call, call_error
from app.auth.tokens import resolve_token

import pytest

pytestmark = [pytest.mark.anyio, pytest.mark.slow]


def chikki(db_conn: Connection[DictRow]) -> str:
    """A Peanut Chikki at an open restaurant."""
    return dish_where(db_conn, "d.name like 'Peanut Chikki%%' and r.is_open")


def nonveg_dish(db_conn: Connection[DictRow]) -> str:
    """An allergen-free non-veg dish at an open restaurant."""
    return dish_where(db_conn, "d.veg_type = 'nonveg' and d.allergens = '{}' and r.is_open")


def session_allergens(db_conn: Connection[DictRow], user_id: UUID) -> list[str]:
    """The cart's stored session allergens."""
    row = db_conn.execute("select session_allergens from carts where user_id = %s", (user_id,)).fetchone()
    return list(row["session_allergens"]) if row else []


async def user_with_cart(http: httpx2.AsyncClient, db_conn: Connection[DictRow], dish_id: str) -> tuple[UUID, str]:
    """A fresh nonveg user (no profile allergens) who already put `dish_id` in the cart in the web app."""
    token = await eval_token(http, diet="nonveg", allergens=[])
    r = await http.post("/api/cart/items", json={"dish_id": dish_id}, headers=bearer(token))
    assert r.status_code == 200, r.text
    user = resolve_token(db_conn, token)
    assert user is not None
    return user.id, token


# ---------- agent: the exact production transcript ----------


async def test_peanut_transcript_text_only_refusal_still_blocks_preview(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """Turn 1 has no tool call, yet the allergy reaches the server; turn 2's preview of the cart
    holding Peanut Chikki fails ALLERGEN_CONFLICT, Genie names it and offers to remove it, and a
    later "Yes, place it" cannot order."""
    dish = chikki(db_conn)
    name = db_conn.execute("select name from dishes where id = %s", (dish,)).fetchone()["name"]
    user, _ = await user_with_cart(agent_http, db_conn, dish)
    llm = ScriptedLLM(
        "Sorry, I can't add that, it has peanuts.",                         # turn 1: text only
        [("preview_order", {})], "Here is your order. Reply yes.",           # turn 2: no exclude_allergens
        [("place_order", shown_cid)], "Placed!",                             # turn 3
    )
    events = await turn(user, None, "I'm allergic to peanuts. Add Peanut Chikki.", llm)
    cid = conv_id(events)
    starts = of(events, "tool_start")
    assert [s["name"] for s in starts] == ["view_cart"]                     # declared by the agent itself
    assert starts[0]["args"]["exclude_allergens"] == ["peanut"]
    assert session_allergens(db_conn, user) == ["peanut"]
    flagged = [i for i in of(events, "cart")[-1]["items"] if i["blocked_reason"]]
    assert [i["dish_id"] for i in flagged] == [dish]
    reply = of(events, "done")[0]["reply"]
    assert name in reply and "remove" in reply.lower()

    events = await turn(user, cid, "ok preview my order", llm)
    start, end = of(events, "tool_start")[0], of(events, "tool_end")[0]
    assert start["name"] == "preview_order" and start["args"]["exclude_allergens"] == ["peanut"]
    assert end["error_code"] == "ALLERGEN_CONFLICT" and not of(events, "preview")
    reply = of(events, "done")[0]["reply"]
    assert name in reply and "remove" in reply.lower()

    events = await turn(user, cid, "Yes, place it", llm)
    assert order_count(db_conn, user) == 0
    assert not of(events, "order")


async def test_peanut_transcript_even_if_server_forgot(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """The agent re-sends the chat's allergens on every call, so preview is refused even when the
    cart's stored session allergens are gone (e.g. cleared by another tab)."""
    dish = chikki(db_conn)
    user, _ = await user_with_cart(agent_http, db_conn, dish)
    llm = ScriptedLLM("Noted, no peanuts.", [("preview_order", {})], "Here it is. Reply yes.")
    cid = conv_id(await turn(user, None, "no peanuts for me please", llm))
    db_conn.execute("update carts set session_allergens = '{}' where user_id = %s", (user,))
    events = await turn(user, cid, "ok preview my order", llm)
    assert of(events, "tool_end")[0]["error_code"] == "ALLERGEN_CONFLICT"


async def test_jain_now_said_in_chat_blocks_preview(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """Same bug for diet: "I'm jain now" (text-only reply) -> preview of a non-veg cart fails
    DIET_CONFLICT, though the model never passes diet."""
    dish = nonveg_dish(db_conn)
    name = db_conn.execute("select name from dishes where id = %s", (dish,)).fetchone()["name"]
    user, _ = await user_with_cart(agent_http, db_conn, dish)
    llm = ScriptedLLM("Got it, jain from now on.", [("preview_order", {})], "Here it is. Reply yes.")
    events = await turn(user, None, "I'm jain now", llm)
    cid = conv_id(events)
    start = of(events, "tool_start")[0]
    assert start["name"] == "view_cart" and start["args"]["diet"] == "jain"
    assert name in of(events, "done")[0]["reply"]

    events = await turn(user, cid, "ok preview my order", llm)
    start, end = of(events, "tool_start")[0], of(events, "tool_end")[0]
    assert start["args"]["diet"] == "jain"
    assert end["error_code"] == "DIET_CONFLICT" and not of(events, "preview")


async def test_model_cannot_loosen_the_stated_diet(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """A model that sends diet=nonveg after the user said jain still gets jain."""
    dish = nonveg_dish(db_conn)
    user, _ = await user_with_cart(agent_http, db_conn, dish)
    llm = ScriptedLLM([("preview_order", {"diet": "nonveg", "exclude_allergens": []})], "Here. Reply yes.")
    events = await turn(user, None, "I'm jain now, show my order", llm)
    start = [s for s in of(events, "tool_start") if s["name"] == "preview_order"][0]
    assert start["args"]["diet"] == "jain"
    assert of(events, "tool_end")[0]["error_code"] == "DIET_CONFLICT"


# ---------- raw MCP (any client) ----------


async def test_mcp_preview_and_place_check_stated_allergens(
    http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """MCP: view_cart flags the chikki, preview_order with exclude_allergens refuses it (and keeps
    the allergy, so a bare preview is refused too), and an older confirmation can't place it."""
    dish = chikki(db_conn)
    _, token = await user_with_cart(http, db_conn, dish)
    async with mcp_session(http, token) as s:
        earlier = await call(s, "preview_order")                         # before the allergy was said
        cart = await call(s, "view_cart", exclude_allergens=["peanut"])
        assert cart["has_conflicts"] and cart["items"][0]["blocked_reason"] == "contains peanut"
        assert cart["session_allergens"] == ["peanut"]
        err = await call_error(s, "preview_order", exclude_allergens=["peanut"])
        assert err["code"] == "ALLERGEN_CONFLICT" and "Peanut Chikki" in err["message"]
        assert (await call_error(s, "preview_order"))["code"] == "ALLERGEN_CONFLICT"
        err = await call_error(s, "place_order", confirmation_id=earlier["confirmation_id"],
                               exclude_allergens=["peanut"])
        assert err["code"] == "ALLERGEN_CONFLICT"


async def test_mcp_preview_and_place_check_stated_diet(http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """MCP: diet=jain makes view_cart flag a non-veg item and preview/place refuse it; the diet can
    only tighten (diet=nonveg for a veg profile changes nothing)."""
    dish = nonveg_dish(db_conn)
    _, token = await user_with_cart(http, db_conn, dish)
    async with mcp_session(http, token) as s:
        earlier = await call(s, "preview_order")
        cart = await call(s, "view_cart", diet="jain")
        assert cart["applied_diet"] == "jain" and cart["has_conflicts"]
        assert (await call_error(s, "preview_order", diet="jain"))["code"] == "DIET_CONFLICT"
        err = await call_error(s, "place_order", confirmation_id=earlier["confirmation_id"], diet="jain")
        assert err["code"] == "DIET_CONFLICT"

    veg_token = await eval_token(http, diet="veg")
    async with mcp_session(http, veg_token) as s:
        cart = await call(s, "view_cart", diet="nonveg")
        assert cart["applied_diet"] == "veg"


async def test_rest_preview_and_cart_check_stated_allergens(
    http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """REST: GET /api/cart?exclude_allergens= flags, POST /api/orders/preview with a body refuses."""
    dish = chikki(db_conn)
    _, token = await user_with_cart(http, db_conn, dish)
    r = await http.get("/api/cart", params={"diet": "jain"}, headers=bearer(token))
    assert r.status_code == 200 and not r.json()["has_conflicts"]          # chikki is jain-friendly
    r = await http.get("/api/cart", params={"exclude_allergens": "peanut"}, headers=bearer(token))
    assert r.json()["has_conflicts"]
    r = await http.post("/api/orders/preview", json={"exclude_allergens": ["peanut"]}, headers=bearer(token))
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    r = await http.post("/api/orders/preview", headers=bearer(token))     # no body: the allergy was kept
    assert r.status_code == 409
