"""ONE optional live smoke test against the real LLM (Gemini, Groq fallback). Skipped unless
GEMINI_API_KEY is set. Costs a few cents at most; deselect with -m "not live"."""
from __future__ import annotations

import httpx2
import pytest
from psycopg import Connection
from psycopg.rows import DictRow

from app.agent.llm import default_llm
from app.config import get_settings
from tests.test_agent import agent_http, new_user, of, order_count  # noqa: F401  (agent_http is a fixture)
from app.agent.genie import run_turn

_key = get_settings().gemini_api_key
pytestmark = [
    pytest.mark.anyio,
    pytest.mark.live,
    pytest.mark.slow,
    pytest.mark.skipif(not (_key and _key.get_secret_value()), reason="GEMINI_API_KEY is not set"),
]


async def test_live_veg_biryani_ends_at_preview(agent_http: httpx2.AsyncClient, db_conn: Connection[DictRow]) -> None:  # noqa: F811
    """A clear request ends at a preview (items, total, ETA) and never at an order."""
    user = await new_user(agent_http, db_conn, diet="veg", budget=300)
    events = [e async for e in run_turn(user, None, "veg biryani under 300 in Bengaluru", llm=default_llm())]
    assert not of(events, "error"), of(events, "error")
    assert of(events, "preview"), [e.data for e in events if e.type == "tool_end"]
    assert not of(events, "order") and order_count(db_conn, user) == 0
    assert of(events, "done")[0]["reply"].strip()
