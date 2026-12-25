"""Reopening a chat redraws its order ticket and tracker: the turn's preview and order payloads are
stored with its final assistant message and come back from GET /api/conversations/{id}."""
from __future__ import annotations

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from tests.test_agent import ScriptedLLM, agent_http, cheap_dish, conv_id, new_user, shown_cid, turn  # noqa: F401

pytestmark = [pytest.mark.anyio, pytest.mark.slow]


async def test_preview_and_order_are_stored_with_the_final_message(
    agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]  # noqa: F811
) -> None:
    """Turn 1 stores the preview (same confirmation_id), turn 2 the placed order; other turns neither."""
    user = await new_user(agent_http, db_conn)
    dish, _ = cheap_dish(db_conn)
    llm = ScriptedLLM([("add_to_cart", {"dish_id": dish}), ("preview_order", {})], "Here it is. Reply yes.",
                      [("place_order", shown_cid)], "Placed!")
    events = await turn(user, None, f"add {dish} and show me the order", llm)
    cid = conv_id(events)
    preview = next(e.data for e in events if e.type == "preview")
    await turn(user, cid, "yes", llm)
    rows = db_conn.execute(
        "select turn, content from messages where conversation_id = %s and role = 'assistant' "
        "and content ? 'reply' order by turn", (cid,),
    ).fetchall()
    assert rows[0]["content"]["preview"]["confirmation_id"] == preview["confirmation_id"]
    assert "order" not in rows[0]["content"]
    assert rows[1]["content"]["order"]["status"] == "PLACED" and "preview" not in rows[1]["content"]
