"""FastAPI app: routers, CORS, error shape, DB pool lifecycle, /health. (/mcp is mounted later.)"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from psycopg import Error as PsycopgError
from psycopg_pool import PoolTimeout

from app import db
from app.api import auth, cart, eval as eval_api, orders, profile, restaurants
from app.config import get_settings
from app.errors import install_error_handlers


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Open the DB pool on startup, close it on shutdown."""
    db.open_pool()
    try:
        yield
    finally:
        db.close_pool()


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
app.include_router(restaurants.router)
app.include_router(cart.router)
app.include_router(orders.router)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    """Liveness plus a DB check. Always 200 so a DB blip doesn't make the host restart us."""
    try:
        db_ok = db.ping()
    except (PsycopgError, PoolTimeout):
        db_ok = False
    return {"status": "ok", "db": "up" if db_ok else "down"}
