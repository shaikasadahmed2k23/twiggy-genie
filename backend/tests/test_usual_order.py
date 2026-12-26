"""Preference memory (G2): "my usual" / "same as last time" / "pichli baar wala" re-orders the last
order through the existing tools: track_order with no id returns the most recent order's items, they
are re-added with add_to_cart (still checked against diet and allergens) and previewed. No new tool."""
from __future__ import annotations

from typing import Any
from uuid import UUID

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app.agent.llm import LLMRequest
from tests.conftest import bearer, dish_where, eval_token
from tests.test_agent import ScriptedLLM, agent_http, conv_id, last_result, of, turn  # noqa: F401
from app.auth.tokens import resolve_token

pytestmark = [pytest.mark.anyio, pytest.mark.slow]


async def user_with_past_order(http: httpx2.AsyncClient, db_conn: Connection[DictRow], dish_id: str,
                               quantity: int = 2) -> tuple[UUID, str]:
    """A fresh user who already ordered `quantity` x dish_id (through REST, as in the web app)."""
    token = await eval_token(http, diet="nonveg", allergens=[], budget=5000)
    h = bearer(token)
    assert (await http.post("/api/cart/items", json={"dish_id": dish_id, "quantity": quantity}, headers=h)).status_code == 200
    cid = (await http.post("/api/orders/preview", headers=h)).json()["confirmation_id"]
    assert (await http.post("/api/orders", json={"confirmation_id": cid}, headers=h)).status_code == 201
    user = resolve_token(db_conn, token)
    assert user is not None
    return user.id, token


def readd_last_order(request: LLMRequest) -> list[tuple[str, dict[str, Any]]]:
    """What a model does with the track_order result: re-add each item with its quantity."""
    order = last_result(request, "track_order")
    return [("add_to_cart", {"dish_id": i["dish_id"], "quantity": i["quantity"], "mode": "set"}) for i in order["items"]]


class UsualLLM(ScriptedLLM):
    """ScriptedLLM whose middle step is computed from the track_order result."""

    async def stream(self, request: LLMRequest):  # type: ignore[override]
        """Expand a callable step into tool calls built from the request."""
        if self.steps and callable(self.steps[0]):
            self.steps[0] = self.steps[0](request)
        async for chunk in super().stream(request):
            yield chunk


async def test_my_usual_reorders_the_last_order_and_previews(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """"pichli baar wala" -> track_order() -> the same items re-added -> preview, nothing placed."""
    dish = dish_where(db_conn, "r.is_open and d.allergens = '{}' and d.price < 300")
    user, _ = await user_with_past_order(agent_http, db_conn, dish, 2)
    llm = UsualLLM([("track_order", {})], readd_last_order, [("preview_order", {})], "Same as last time. Reply yes.")
    events = await turn(user, None, "pichli baar wala order kar do", llm)
    names = [s["name"] for s in of(events, "tool_start")]
    assert names == ["track_order", "add_to_cart", "preview_order"]
    assert of(events, "tool_start")[0]["args"] == {}          # no id: the most recent order
    preview = of(events, "preview")[0]
    assert [(i["dish_id"], i["quantity"]) for i in preview["items"]] == [(dish, 2)]
    assert "place_order" not in names                          # previewed, not placed
    assert db_conn.execute("select count(*) as n from orders where user_id = %s", (user,)).fetchone()["n"] == 1


async def test_my_usual_is_still_allergen_checked(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """The last order had peanuts; the user now says they're allergic: re-adding it is refused."""
    dish = dish_where(db_conn, "r.is_open and 'peanut' = any(d.allergens)")
    user, _ = await user_with_past_order(agent_http, db_conn, dish, 1)
    llm = UsualLLM([("track_order", {})], readd_last_order, "That has peanuts, so I can't add it.")
    events = await turn(user, None, "my usual please, but I'm allergic to peanuts now", llm)
    ends = [e for e in of(events, "tool_end") if e["name"] == "add_to_cart"]
    assert ends and ends[0]["error_code"] == "ALLERGEN_CONFLICT"
    assert not of(events, "preview")
