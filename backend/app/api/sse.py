"""Server-Sent Events helpers shared by the chat and order-tracking streams."""
from __future__ import annotations

import json
from typing import Any

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",  # no-transform: proxies must not buffer or compress
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}
PING = ": ping\n\n"  # an SSE comment: keeps proxies from closing an idle stream


def sse(event: str, data: Any) -> str:
    """One Server-Sent Event."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
