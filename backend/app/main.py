"""FastAPI app: REST routers, the MCP endpoint at /mcp, CORS, error shape, DB pool lifecycle, /health."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from psycopg import Error as PsycopgError
from psycopg_pool import PoolTimeout

from app import db
from app.api import auth, cart, chat, eval as eval_api, mcp_tokens, orders, profile, restaurants, suggestions
from app.config import get_settings
from app.errors import install_error_handlers
from app.mcp_server.server import mcp_endpoint, run_session_manager


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Open the DB pool and run the MCP session manager; close both on shutdown.

    The MCP app is not mounted as a sub-application, and a sub-app's lifespan would not run
    anyway, so the session manager is started here.
    """
    db.open_pool()
    try:
        async with run_session_manager():
            yield
    finally:
        db.close_pool()


# Our own loggers (app.*) at INFO, e.g. Genie's per-request token counts and LLM failures.
_app_log = logging.getLogger("app")
if not _app_log.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _app_log.addHandler(_handler)
    _app_log.setLevel(logging.INFO)

app = FastAPI(title="Twiggy Genie API", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_methods=["*"],
    allow_headers=["*"],
)
install_error_handlers(app)

app.include_router(auth.router)
app.include_router(profile.router)
app.include_router(eval_api.router)
app.include_router(mcp_tokens.router)
app.include_router(restaurants.router)
app.include_router(cart.router)
app.include_router(orders.router)
app.include_router(chat.router)
app.include_router(suggestions.router)

# Both spellings are real routes: a Mount would 307-redirect /mcp -> /mcp/, which MCP clients don't follow.
app.router.add_route("/mcp", mcp_endpoint, include_in_schema=False)
app.router.add_route("/mcp/", mcp_endpoint, include_in_schema=False)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    """Liveness plus a DB check. Always 200 so a DB blip doesn't make the host restart us."""
    try:
        db_ok = db.ping()
    except (PsycopgError, PoolTimeout):
        db_ok = False
    return {"status": "ok", "db": "up" if db_ok else "down"}
