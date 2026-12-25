"""Eval failures #3, #10, #34 (Day 5): a search that matched nothing left the model guessing. It named
dishes no tool had returned ("chicken curry" in a city that has none), asked a vague question, or ran
16 near-identical searches until the tool limit, and then gave an empty reply. Now:
- after a search with a query or cuisine finds nothing, the agent itself runs one broader search
  (same limits, no query/cuisine) and gives the model those `alternatives`;
- an empty answer to the final tools-off call gets one plain-text nudge instead of the fallback."""
from __future__ import annotations

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from tests.test_agent import ScriptedLLM, agent_http, last_result, new_user, of, turn  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.slow]


async def test_search_with_no_match_brings_alternatives(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """A query nothing matches -> one agent-run broader search with the same max_price; the model
    sees no_match, the note, and real alternatives within the price. (Hyderabad's cheapest veg dish is
    Rs 184, so 200.)"""
    user = await new_user(agent_http, db_conn, city="Hyderabad", diet="veg")
    llm = ScriptedLLM([("search_restaurants", {"query": "zzqx dessert", "max_price": 200})], "Nothing like that here.")
    events = await turn(user, None, "a zzqx dessert under 200", llm)
    starts = of(events, "tool_start")
    assert [s["args"] for s in starts] == [{"query": "zzqx dessert", "max_price": 200}, {"max_price": 200}]
    seen = last_result(llm.requests[1], "search_restaurants")
    assert seen["no_match"] is True and "Never name a dish" in seen["note"]
    alternatives = seen["alternatives"]["restaurants"]
    assert alternatives and all(d[2] <= 200 for r in alternatives for d in r["dishes"])  # price_rs column
    assert of(events, "done")[0]["usage"]["tool_calls"] == 1                            # not the model's budget


async def test_no_second_search_when_the_first_had_no_words(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """A search with no query or cuisine that finds nothing is not repeated (nothing to broaden)."""
    user = await new_user(agent_http, db_conn, city="Hyderabad", diet="veg")
    llm = ScriptedLLM([("search_restaurants", {"max_price": 1})], "Nothing that cheap.")
    events = await turn(user, None, "anything for 1 rupee", llm)
    assert len(of(events, "tool_start")) == 1


async def test_empty_final_reply_after_tool_limit_gets_a_nudge(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """At the tool limit the tools-off call answers with nothing; one nudge, then real words (not the
    "Sorry, I couldn't finish that" fallback)."""
    user = await new_user(agent_http, db_conn)
    eight = [("view_cart", {})] * 8
    llm = ScriptedLLM(eight, "", "I checked your cart several times: it is empty. What would you like?")
    events = await turn(user, None, "check my cart", llm)
    reply = of(events, "done")[0]["reply"].strip()
    assert reply.startswith("I checked your cart") and "couldn't finish" not in reply
    assert "No more tool calls" in llm.requests[-1].messages[-1].text
