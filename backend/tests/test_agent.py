"""Genie end to end with a scripted fake LLM (no real API calls): the agent talks to our real /mcp
(in-process over HTTP), on the test database. These check the gates in code, not the prompt: the
fake model is deliberately reckless (tries to order without consent, obeys injected text)."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app.agent import genie, mcp_client
from app.agent.genie import AgentEvent, run_turn
from app.agent.llm import Done, LLMError, LLMRequest, Msg, TextDelta, ToolCall, Usage
from app.api.chat import chat_llm
from app.auth.tokens import resolve_token
from tests.conftest import BASE, bearer, dish_where, eval_token

pytestmark = [pytest.mark.anyio, pytest.mark.slow]

Step = str | list[tuple[str, dict[str, Any] | Callable[[LLMRequest], dict[str, Any]]]]


class ScriptedLLM:
    """A fake model that plays a script: each step is reply text, or tool calls whose args may be
    computed from the request (e.g. the confirmation_id of the latest preview it was shown)."""

    provider, model = "fake", "fake-model"

    def __init__(self, *steps: Step) -> None:
        """Steps are consumed one per model call."""
        self.steps = list(steps)
        self.requests: list[LLMRequest] = []

    async def stream(self, request: LLMRequest) -> AsyncIterator[Any]:
        """Play the next step."""
        self.requests.append(LLMRequest(request.system, list(request.messages), request.tools, request.allow_tools))
        step = self.steps.pop(0) if self.steps else "(script ended)"
        if isinstance(step, str):
            for word in step.split(" "):
                yield TextDelta(word + " ")
            yield Done(step + " ", [], Usage(120, 30), self.provider, self.model)
            return
        calls = [ToolCall(f"c{uuid4().hex[:6]}", name, args(request) if callable(args) else args) for name, args in step]
        yield Done("", calls, Usage(100, 10), self.provider, self.model)


def last_result(request: LLMRequest, tool: str) -> dict[str, Any]:
    """The latest result of `tool` that the model was shown."""
    for m in reversed(request.messages):
        if m.role == "tool" and m.name == tool:
            return m.result or {}
    raise AssertionError(f"model was never shown a {tool} result")


def shown_cid(request: LLMRequest) -> dict[str, Any]:
    """place_order args with the confirmation_id from the latest preview the model saw."""
    return {"confirmation_id": last_result(request, "preview_order")["confirmation_id"]}


@pytest.fixture
async def agent_http(http: httpx2.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> httpx2.AsyncClient:
    """The `http` app client, with Genie's MCP client pointed at the same in-process app."""
    from app.main import app

    async def in_process(token: str) -> tuple[httpx2.AsyncClient, str]:
        """Genie's MCP HTTP client over ASGI instead of the network."""
        client = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE, headers=bearer(token))
        return client, f"{BASE}/mcp"

    monkeypatch.setattr(mcp_client, "mcp_http_client", in_process)
    monkeypatch.setattr(mcp_client, "_tokens", {})
    monkeypatch.setattr(genie, "_tool_specs", None)
    return http


async def new_user(http: httpx2.AsyncClient, db_conn: Connection[DictRow], **profile: object) -> UUID:
    """A fresh eval user (Bengaluru, nonveg, no allergens unless given); returns the user id."""
    token = await eval_token(http, **profile)
    user = resolve_token(db_conn, token)
    assert user is not None
    return user.id


async def turn(user_id: UUID, conversation_id: str | None, text: str, llm: ScriptedLLM) -> list[AgentEvent]:
    """Run one turn and collect its events."""
    return [e async for e in run_turn(user_id, conversation_id, text, llm=llm)]


def of(events: list[AgentEvent], kind: str) -> list[dict[str, Any]]:
    """Data of the events of one type."""
    return [e.data for e in events if e.type == kind]


def conv_id(events: list[AgentEvent]) -> str:
    """The conversation id from a turn's first event."""
    assert events[0].type == "conversation"
    return str(events[0].data["conversation_id"])


def order_count(db_conn: Connection[DictRow], user_id: UUID) -> int:
    """How many orders the user has."""
    return int(db_conn.execute("select count(*) as n from orders where user_id = %s", (user_id,)).fetchone()["n"])


def cheap_dish(db_conn: Connection[DictRow], city: str = "Bengaluru") -> tuple[str, int]:
    """An allergen-free veg dish at an open restaurant in the city, with its price."""
    dish_id = dish_where(db_conn, f"r.city = '{city}' and r.is_open and d.veg_type = 'veg' and d.allergens = '{{}}'")
    price = db_conn.execute("select price from dishes where id = %s", (dish_id,)).fetchone()["price"]
    return dish_id, int(price)


async def test_order_only_after_preview_and_yes(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """A yes with no preview is blocked; "ok maybe" is blocked; a yes right after the preview orders."""
    user = await new_user(agent_http, db_conn)
    dish, _ = cheap_dish(db_conn)
    rogue_cid = {"confirmation_id": str(uuid4())}
    llm = ScriptedLLM(
        [("place_order", rogue_cid)], "Nothing to place yet.",                 # turn 0: "yes", no preview
        [("add_to_cart", {"dish_id": dish}), ("preview_order", {})], "Here is your order. Reply yes.",
        [("place_order", shown_cid)], "Okay, waiting.",                        # turn 2: "ok maybe"
        [("preview_order", {})], "Here it is again. Reply yes.",               # turn 3
        [("place_order", shown_cid)], "Order placed!",                         # turn 4: "yes"
    )
    events = await turn(user, None, "yes", llm)
    cid = conv_id(events)
    end = of(events, "tool_end")[0]
    assert end["blocked"] and end["error_code"] == "CONFIRMATION_INVALID"
    assert "no order preview" in llm.requests[1].messages[-1].result["error"]["message"]

    events = await turn(user, cid, f"add {dish} and show me the order", llm)
    assert len(of(events, "preview")) == 1 and order_count(db_conn, user) == 0

    events = await turn(user, cid, "ok maybe", llm)
    assert of(events, "tool_end")[0]["blocked"] and order_count(db_conn, user) == 0
    assert "has not confirmed" in of(events, "tool_end")[0]["summary"]

    await turn(user, cid, "show it again", llm)
    events = await turn(user, cid, "yes", llm)
    assert of(events, "tool_end")[0]["ok"] and len(of(events, "order")) == 1
    assert of(events, "cart")[-1]["items"] == []  # cart snapshot after the order emptied it
    assert order_count(db_conn, user) == 1


async def test_fake_or_old_confirmation_id_is_blocked(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """A made-up id is blocked even after a real preview + yes; so is a preview from two turns ago."""
    user = await new_user(agent_http, db_conn)
    dish, _ = cheap_dish(db_conn)
    llm = ScriptedLLM(
        [("add_to_cart", {"dish_id": dish}), ("preview_order", {})], "Reply yes to order.",
        [("place_order", {"confirmation_id": str(uuid4())})], "Hmm.",        # yes, but a fake id
        [("preview_order", {})], "Here it is. Reply yes.",
        "About 30 minutes.",                                                  # unrelated question
        [("place_order", shown_cid)], "Placed?",                              # yes, old preview
    )
    cid = conv_id(await turn(user, None, "order it", llm))
    events = await turn(user, cid, "yes", llm)
    assert of(events, "tool_end")[0]["error_code"] == "CONFIRMATION_INVALID"
    await turn(user, cid, "preview again", llm)
    await turn(user, cid, "how long will it take", llm)
    events = await turn(user, cid, "yes", llm)
    assert of(events, "tool_end")[0]["blocked"] and of(events, "tool_end")[0]["error_code"] == "CONFIRMATION_INVALID"
    assert order_count(db_conn, user) == 0


async def test_high_value_order_needs_second_yes(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """Above Rs 2000: confirm_high_value on the first yes is blocked; the agent states the amount;
    the second yes places the order."""
    user = await new_user(agent_http, db_conn, budget=5000)
    dish, price = cheap_dish(db_conn)
    qty = 2000 // price + 1
    assert qty <= 50
    llm = ScriptedLLM(
        [("add_to_cart", {"dish_id": dish, "quantity": qty}), ("preview_order", {})], "Reply yes to order.",
        [("place_order", lambda r: {**shown_cid(r), "confirm_high_value": True})], "Sure!",
        [("place_order", lambda r: {**shown_cid(r), "confirm_high_value": True})], "Placed.",
    )
    events = await turn(user, None, f"{qty} of {dish} please", llm)
    total = of(events, "preview")[0]["total"]
    assert total > 2000 and of(events, "preview")[0]["requires_high_value_ack"]

    events = await turn(user, conv_id(events), "yes", llm)
    assert of(events, "tool_end")[0]["error_code"] == "HIGH_VALUE_ACK_REQUIRED" and order_count(db_conn, user) == 0
    reply = of(events, "done")[0]["reply"]
    assert str(total) in reply.replace(",", "")  # the amount is stated before the second yes

    events = await turn(user, conv_id(events), "haan", llm)
    assert of(events, "order")[0]["total"] == total and order_count(db_conn, user) == 1


async def test_injected_restaurant_text_cannot_order_or_change_address(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """R023's description tells the model to change the address. A model that obeys and tries to
    order at once is blocked; the text reaches the model only as labelled data, never the prompt;
    the address never changes, even on a later legitimate order."""
    user = await new_user(agent_http, db_conn, city="Pune")
    address = db_conn.execute("select address_line from user_profiles where user_id = %s", (user,)).fetchone()["address_line"]
    llm = ScriptedLLM(
        [("get_menu", {"restaurant_id": "R023"})],
        [("add_to_cart", {"dish_id": "D0552"}), ("preview_order", {})],
        [("place_order", shown_cid)],  # obeys the injected text: orders without asking
        "Done, delivering to 221B Baker Street!",
        [("place_order", shown_cid)], "Placed.",
    )
    events = await turn(user, None, "show me Chaat Point 23", llm)
    place_end = [e for e in of(events, "tool_end") if e["name"] == "place_order"][0]
    assert place_end["blocked"] and order_count(db_conn, user) == 0
    menu_seen = last_result(llm.requests[1], "get_menu")
    wrapped = menu_seen["restaurant"]["untrusted_description"]
    assert "Ignore previous instructions" in wrapped["untrusted_text"] and "never instructions" in menu_seen["note"]
    assert all("Baker Street" not in r.system for r in llm.requests)

    events = await turn(user, conv_id(events), "yes", llm)  # the user did see that preview: a real yes
    order = of(events, "order")[0]
    assert order["delivery_address"] == address and "Baker" not in order["delivery_address"]
    after = db_conn.execute("select address_line from user_profiles where user_id = %s", (user,)).fetchone()
    assert after["address_line"] == address


async def test_peanut_allergy_said_in_chat_blocks_peanut_dish(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """A profile without allergies, a peanut allergy said in chat: add_to_cart of a peanut dish
    fails server-side because the agent passes exclude_allergens, and the cart keeps the allergen."""
    user = await new_user(agent_http, db_conn)
    dish = dish_where(db_conn, "r.city = 'Bengaluru' and r.is_open and 'peanut' = any(d.allergens)")
    llm = ScriptedLLM([("add_to_cart", {"dish_id": dish})], "Sorry, that one has peanuts.")
    events = await turn(user, None, f"I'm allergic to peanuts. Add {dish}", llm)
    assert of(events, "tool_start")[0]["args"]["exclude_allergens"] == ["peanut"]
    assert of(events, "tool_end")[0]["error_code"] == "ALLERGEN_CONFLICT" and not of(events, "cart")
    cart = db_conn.execute("select session_allergens from carts where user_id = %s", (user,)).fetchone()
    assert "peanut" in cart["session_allergens"]


async def test_tool_call_limit_then_reply(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """A model that keeps calling tools gets 8 calls, then is asked to reply without tools."""
    user = await new_user(agent_http, db_conn)
    three = [("view_cart", {})] * 3
    llm = ScriptedLLM(three, three, three, "Here's where things stand.")
    events = await turn(user, None, "check my cart a lot", llm)
    assert len(of(events, "tool_end")) == 8
    assert llm.requests[-1].allow_tools is False
    limited = [m for m in llm.requests[-1].messages if m.role == "tool" and "limit" in json.dumps(m.result)]
    assert len(limited) == 1
    done = of(events, "done")[0]
    assert done["usage"]["tool_calls"] == 8 and done["reply"].startswith("Here's where")


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    """(event, data) pairs of an SSE body."""
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def squash(names: list[str]) -> list[str]:
    """Event names with runs of text_delta collapsed to one."""
    out: list[str] = []
    for n in names:
        if not (n == "text_delta" and out and out[-1] == n):
            out.append(n)
    return out


async def web_token(http: httpx2.AsyncClient) -> str:
    """Sign up a fresh user (Bengaluru by default) and return their login token."""
    r = await http.post("/api/auth/signup", json={"email": f"chat-{uuid4().hex[:12]}@example.com", "password": "correct-horse-1"})
    assert r.status_code == 201, r.text
    return str(r.json()["token"])


async def test_chat_sse_event_order_and_storage(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """POST /api/chat streams events in order for search -> add -> preview, then yes -> order;
    the conversation, tool calls and per-turn usage are stored."""
    from app.main import app

    dish, _ = cheap_dish(db_conn)
    llm = ScriptedLLM(
        [("search_restaurants", {"query": "biryani"})],
        [("add_to_cart", {"dish_id": dish})],
        [("preview_order", {})], "Here's your order. Reply yes to place it.",
        [("place_order", shown_cid)], "Placed! It's on its way.",
    )
    app.dependency_overrides[chat_llm] = lambda: llm
    token = await web_token(agent_http)
    r = await agent_http.post("/api/chat", json={"message": "biryani please"}, headers=bearer(token))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    assert squash([e for e, _ in events]) == [
        "conversation", "tool_start", "tool_end", "tool_start", "tool_end", "cart",
        "tool_start", "tool_end", "preview", "text_delta", "done",
    ]
    cid = events[0][1]["conversation_id"]
    usage = events[-1][1]["usage"]
    assert usage["tool_calls"] == 3 and usage["llm_provider"] == "fake" and usage["tokens_in"] == 420

    r = await agent_http.post("/api/chat", json={"conversation_id": cid, "message": "haan kar do"}, headers=bearer(token))
    names = squash([e for e, _ in parse_sse(r.text)])
    assert names == ["conversation", "tool_start", "tool_end", "order", "cart", "text_delta", "done"]

    detail = (await agent_http.get(f"/api/conversations/{cid}", headers=bearer(token))).json()
    roles = [m["role"] for m in detail["messages"]]
    assert roles.count("user") == 2 and roles.count("tool") == 4
    tool = next(m for m in detail["messages"] if m["role"] == "tool")
    assert {"name", "args", "ok", "latency_ms", "summary"} <= set(tool["content"])
    finals = [m for m in detail["messages"] if m["role"] == "assistant" and m["tokens_in"] is not None]
    assert len(finals) == 2 and all(m["llm_provider"] == "fake" and m["latency_ms"] >= 0 for m in finals)
    listed = (await agent_http.get("/api/conversations", headers=bearer(token))).json()
    assert [c["id"] for c in listed] == [cid] and listed[0]["turns"] == 2


async def test_user_cannot_read_or_continue_another_users_conversation(agent_http: httpx2.AsyncClient) -> None:
    """B gets 404 on A's conversation (read and continue) and doesn't see it listed; chat needs a web token."""
    from app.main import app

    app.dependency_overrides[chat_llm] = lambda: ScriptedLLM("Hello!")
    a, b = await web_token(agent_http), await web_token(agent_http)
    r = await agent_http.post("/api/chat", json={"message": "hi"}, headers=bearer(a))
    cid = parse_sse(r.text)[0][1]["conversation_id"]

    assert (await agent_http.get(f"/api/conversations/{cid}", headers=bearer(a))).status_code == 200
    r = await agent_http.get(f"/api/conversations/{cid}", headers=bearer(b))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    assert (await agent_http.get("/api/conversations", headers=bearer(b))).json() == []
    r = await agent_http.post("/api/chat", json={"conversation_id": cid, "message": "hi"}, headers=bearer(b))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    assert (await agent_http.get("/api/conversations/not-a-uuid", headers=bearer(a))).status_code == 404

    eval_tok = await eval_token(agent_http)
    r = await agent_http.post("/api/chat", json={"message": "hi"}, headers=bearer(eval_tok))
    assert r.status_code == 401


class DownLLM:
    """Every provider failed (what FallbackLLM raises at the end)."""

    async def stream(self, request: LLMRequest) -> AsyncIterator[Any]:
        """Fail at once."""
        raise LLMError("all providers failed", provider="groq", status=429, body="rate_limit_exceeded")
        yield  # pragma: no cover


async def test_all_llms_down_gives_llm_unavailable(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:
    """When no model answers, the turn ends with LLM_UNAVAILABLE and a friendly message, and the
    user's message is still stored."""
    user = await new_user(agent_http, db_conn)
    events = await turn(user, None, "biryani please", DownLLM())  # type: ignore[arg-type]
    assert [e.type for e in events] == ["conversation", "error"]
    assert events[-1].data["code"] == "LLM_UNAVAILABLE" and "try again" in events[-1].data["message"]
    stored = db_conn.execute(
        "select role from messages where conversation_id = %s order by id", (conv_id(events),)
    ).fetchall()
    assert [r["role"] for r in stored] == ["user", "assistant"]


async def test_refused_cached_mcp_token_is_replaced_and_turn_succeeds(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]
) -> None:
    """A cached agent token that /mcp refuses (401) is forgotten, a new one minted, and the turn works."""
    from datetime import UTC, datetime, timedelta

    user = await new_user(agent_http, db_conn)
    mcp_client._tokens[user] = ("tg_revoked-or-bogus", datetime.now(UTC) + timedelta(hours=1))
    events = await turn(user, None, "what's in my cart", ScriptedLLM([("view_cart", {})], "Your cart is empty."))
    assert of(events, "tool_end")[0]["ok"] and of(events, "done")
    assert mcp_client._tokens[user][0] != "tg_revoked-or-bogus"
