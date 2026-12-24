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
    """A clear request ends at a preview (items, total, ETA) and never at an order; Gemini answers.

    Hyderabad, not Bengaluru: the dataset has no biryani at all in Bengaluru (its 350 biryani dishes
    are in Hyderabad, Chennai and Mumbai), so there the right answer is "none here", not a preview.
    """
    user = await new_user(agent_http, db_conn, diet="veg", budget=300, city="Hyderabad")
    events = [e async for e in run_turn(user, None, "veg biryani under 300 in Hyderabad", llm=default_llm())]
    for e in events:  # shown by pytest -rP (or on failure): what the model did
        if e.type in ("tool_start", "tool_end", "preview", "error"):
            print(e.type, {k: v for k, v in e.data.items() if k in ("name", "args", "ok", "error_code", "summary",
                                                                      "total", "eta_minutes", "code", "message")})
    done = (of(events, "done") or [{"reply": "", "usage": {}}])[0]
    usage = done["usage"]
    print("live usage:", {k: usage.get(k) for k in ("llm_provider", "llm_model", "tokens_in", "tokens_out",
                                                     "tokens_in_per_request", "cost_usd", "latency_ms", "tool_calls")})
    print("reply:", done["reply"][:500])
    assert not of(events, "error"), of(events, "error")
    assert of(events, "preview"), "the turn did not end at a preview"
    assert not of(events, "order") and order_count(db_conn, user) == 0
    assert done["reply"].strip()
    assert usage["llm_provider"] == "gemini", "Gemini must answer, not the fallback (see the LLM failure log)"
    assert max(usage["tokens_in_per_request"]) < 4000
