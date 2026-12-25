"""Backend pieces for the web app: live order tracking (SSE), chat turns that survive a browser
disconnect, city-aware suggestions, and the demo login."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app import clock, config
from app.agent.genie import AgentEvent, run_turn
from app.api.chat import detach
from app.auth.tokens import resolve_token
from app.services.demo import DEMO_EMAIL, DEMO_PASSWORD, ensure_demo_user
from app.services.suggestions import SafeDish, build_suggestions
from app.services.users import get_profile, login
from tests.conftest import bearer, dish_where, eval_token
from tests.test_agent import ScriptedLLM, agent_http, new_user  # noqa: F401  (agent_http is a fixture)

pytestmark = pytest.mark.anyio

ORDER_FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    """(event, data) pairs of an SSE body, skipping comments (pings)."""
    out = []
    for block in body.strip().split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        if lines:
            fields = dict(line.split(": ", 1) for line in lines)
            out.append((fields["event"], json.loads(fields["data"])))
    return out


async def place_order(http: httpx2.AsyncClient, db_conn: Connection[DictRow], token: str) -> str:
    """Put one safe dish in the cart and place it; returns the order id."""
    dish = dish_where(db_conn, "r.city = 'Bengaluru' and r.is_open and d.allergens = '{}' and d.price < 400")
    assert (await http.post("/api/cart/items", json={"dish_id": dish}, headers=bearer(token))).status_code == 200
    preview = (await http.post("/api/orders/preview", headers=bearer(token))).json()
    r = await http.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=bearer(token))
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


@pytest.mark.slow
async def test_order_stream_pushes_each_status_until_delivered(
    http: httpx2.AsyncClient, db_conn: Connection[DictRow], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stream sends the order now and on every status change, in lifecycle order, once each,
    and ends at DELIVERED. (Time is fast-forwarded: each clock read is 7 s later.)"""
    token = await eval_token(http)
    order_id = await place_order(http, db_conn, token)
    start, reads = clock.now(), {"n": 0}

    def fast_clock() -> Any:
        reads["n"] += 1
        return start + timedelta(seconds=7 * reads["n"])

    monkeypatch.setattr(clock, "now", fast_clock)
    monkeypatch.setattr(config, "ORDER_STREAM_POLL_SECONDS", 0)
    r = await http.get(f"/api/orders/{order_id}/stream", headers=bearer(token))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    statuses = [data["status"] for event, data in parse_sse(r.text) if event == "order"]
    assert statuses[-1] == "DELIVERED" and len(statuses) == len(set(statuses))
    assert statuses == [s for s in ORDER_FLOW if s in statuses]  # lifecycle order, nothing skipped backwards


@pytest.mark.slow
async def test_order_stream_ends_on_cancel_and_is_owner_only(
    http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """A cancelled order streams CANCELLED once and ends; another user's order is a 404, before streaming."""
    token = await eval_token(http)
    order_id = await place_order(http, db_conn, token)
    assert (await http.post(f"/api/orders/{order_id}/cancel", headers=bearer(token))).status_code == 200
    r = await http.get(f"/api/orders/{order_id}/stream", headers=bearer(token))
    assert [d["status"] for e, d in parse_sse(r.text)] == ["CANCELLED"]
    other = await eval_token(http)
    r = await http.get(f"/api/orders/{order_id}/stream", headers=bearer(other))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    listed = (await http.get("/api/orders", headers=bearer(token))).json()["orders"]
    assert [o["id"] for o in listed] == [order_id]


@pytest.mark.slow
async def test_turn_finishes_and_is_stored_after_disconnect(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """The browser goes away after the first event: the turn still runs to the end and stores
    its tool rows and reply."""
    user = await new_user(agent_http, db_conn)
    events = run_turn(user, None, "what's in my cart", llm=ScriptedLLM([("view_cart", {})], "Your cart is empty."))
    first = await anext(events)
    stream, task = detach(first, events)
    assert (await anext(stream)).startswith("event: conversation")
    await stream.aclose()  # the disconnect
    await task
    rows = db_conn.execute(
        "select role, content from messages where conversation_id = %s order by id", (first.data["conversation_id"],)
    ).fetchall()
    assert [r["role"] for r in rows] == ["user", "assistant", "tool", "assistant"]
    assert rows[-1]["content"]["reply"].startswith("Your cart is empty")


async def test_turn_that_crashes_late_still_ends_with_an_error_event() -> None:
    """If a turn fails outside run_turn's own handling (e.g. storing the reply), the browser gets an
    error event instead of a stream that just stops."""
    async def broken() -> AsyncIterator[AgentEvent]:
        yield AgentEvent("text_delta", {"text": "Hi"})
        raise RuntimeError("database went away")

    stream, task = detach(AgentEvent("conversation", {"conversation_id": "c1"}), broken())
    chunks = [chunk async for chunk in stream]
    await task
    assert [c.split("\n")[0] for c in chunks] == ["event: conversation", "event: text_delta", "event: error"]
    assert '"INTERNAL_ERROR"' in chunks[-1] and "database" not in chunks[-1]


def dish(name: str, price: int, spice: int = 1, cuisine: str = "Biryani", rating: float = 4.0) -> SafeDish:
    """A safe dish for build_suggestions."""
    return SafeDish(name, price, spice, cuisine, rating)


def test_build_suggestions_from_safe_dishes() -> None:
    """Most common dish with a rounded price, a Hinglish spicy prompt, the best cuisine, a second dish."""
    dishes = [dish("Veg Dum Biryani", 228, 3), dish("Veg Dum Biryani (Special)", 286, 3),
              dish("Paneer Biryani", 343, 2), dish("Masala Dosa", 120, 1, "South Indian", 4.5),
              dish("Masala Dosa (Combo)", 150, 1, "South Indian", 4.6)]
    texts = [s.text for s in build_suggestions(dishes, "veg", 500)]
    assert texts == ["Veg Dum Biryani under ₹300", "kuch spicy veg, 300 ke andar", "Best South Indian near me",
                     "Masala Dosa for two"]
    assert build_suggestions([], "veg", 500) == []


def test_open_hours_cross_midnight_and_meal_periods() -> None:
    """18:00-02:00 is open at 01:00 and 18:00, closed at noon; 10:00-23:00 closes at 23:00. Each hour
    maps to one meal; the first prompt follows the time of day."""
    from datetime import time

    from app.services.suggestions import meal_period, open_at

    assert open_at("18:00-02:00", time(1, 0)) and open_at("18:00-02:00", time(18, 0))
    assert not open_at("18:00-02:00", time(12, 0)) and not open_at("18:00-02:00", time(2, 0))
    assert open_at("10:00-23:00", time(10, 0)) and not open_at("10:00-23:00", time(23, 0))
    assert open_at("not hours", time(4, 0))  # malformed: is_open decides
    assert [meal_period(time(h)) for h in (5, 6, 11, 15, 19, 23)] == [
        "late_night", "breakfast", "lunch", "snacks", "dinner", "late_night"]
    dishes = [dish("Veg Dum Biryani", 228, 3), dish("Veg Dum Biryani (Special)", 286, 3),
              dish("Masala Dosa", 120, 1, "South Indian", 4.5)]
    assert build_suggestions(dishes, "veg", 500, "breakfast")[0].text == "Masala Dosa for breakfast under ₹150"
    assert build_suggestions(dishes, "veg", 500, "dinner")[0].text == "Veg Dum Biryani for dinner under ₹300"


def at_ist_hour(monkeypatch: pytest.MonkeyPatch, hour: int) -> None:
    """Make the suggestions service think it is `hour`:00 in India (nothing else's clock moves)."""
    from datetime import datetime

    from app.services import suggestions

    fixed = datetime.now(suggestions.IST).replace(hour=hour, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(suggestions, "ist_now", lambda now=None: fixed)


async def test_late_night_suggestions_only_use_late_restaurants(http: httpx2.AsyncClient, db_conn: Connection[DictRow],
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """At 01:00 IST only 18:00-02:00 restaurants count; in a city with none open late, no prompts."""
    late = {r["city"] for r in db_conn.execute(
        "select city from restaurants where is_open and open_hours = '18:00-02:00'").fetchall()}
    all_cities = {r["city"] for r in db_conn.execute("select distinct city from restaurants").fetchall()}
    at_ist_hour(monkeypatch, 1)
    for city in sorted(all_cities - late)[:1]:
        body = (await http.get("/api/suggestions", headers=bearer(await eval_token(http, city=city)))).json()
        assert body["period"] == "late_night" and body["suggestions"] == []
    for city in sorted(late)[:1]:
        body = (await http.get("/api/suggestions", headers=bearer(await eval_token(http, city=city)))).json()
        assert body["suggestions"] and "late-night" in body["suggestions"][0]["text"]


async def test_suggestions_follow_the_users_city(http: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hyderabad gets biryani (it exists there); Bengaluru never does (it doesn't). At lunch time."""
    at_ist_hour(monkeypatch, 13)
    hyd = (await http.get("/api/suggestions", headers=bearer(await eval_token(http, city="Hyderabad", diet="veg")))).json()
    blr = (await http.get("/api/suggestions", headers=bearer(await eval_token(http, city="Bengaluru", diet="veg")))).json()
    assert hyd["city"] == "Hyderabad" and len(hyd["suggestions"]) == 4
    assert any("Biryani" in s["text"] for s in hyd["suggestions"])
    assert any("ke andar" in s["text"] for s in hyd["suggestions"])
    assert blr["city"] == "Bengaluru" and not any("iryani" in s["text"] for s in blr["suggestions"])


def test_demo_user_is_created_then_reset(db_conn: Connection[DictRow]) -> None:
    """The demo login: Hyderabad, veg, peanut allergy, Rs 500; re-running resets it and login works."""
    user_id, created = ensure_demo_user(db_conn)
    again, created_again = ensure_demo_user(db_conn)
    assert created and not created_again and again == user_id
    profile = get_profile(db_conn, user_id)
    assert (profile.city, profile.diet, profile.allergens, profile.default_budget) == ("Hyderabad", "veg", ["peanut"], 500)
    logged_in, token = login(db_conn, DEMO_EMAIL, DEMO_PASSWORD)
    assert logged_in == user_id and resolve_token(db_conn, token) is not None
