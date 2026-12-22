"""Postgres connection pool (psycopg 3) and the per-request connection dependency."""
from __future__ import annotations

from collections.abc import Iterator

from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from app.config import get_settings
from app.errors import AppError

_pool: ConnectionPool[Connection[DictRow]] | None = None


def open_pool() -> None:
    """Create and open the global pool (called from the app lifespan)."""
    global _pool
    if _pool is not None:
        return
    s = get_settings()
    _pool = ConnectionPool(
        conninfo=s.database_url.get_secret_value(),
        min_size=s.db_pool_min,
        max_size=s.db_pool_max,
        # dict rows everywhere; no server-side prepared statements so the same code also
        # works behind Supabase's transaction pooler (port 6543), not just the session pooler.
        kwargs={"row_factory": dict_row, "prepare_threshold": None},
        open=False,
    )
    # Don't block startup on the DB: the pool keeps retrying in the background, and /health
    # reports db=down meanwhile instead of the process crash-looping on a sleepy free-tier DB.
    _pool.open(wait=False)


def close_pool() -> None:
    """Close the global pool (called on shutdown)."""
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_conn() -> Iterator[Connection[DictRow]]:
    """FastAPI dependency: one connection and one transaction per request.

    Commits when the handler returns normally AND when it raises an AppError: a domain error
    is an expected outcome, and writes made before it are deliberate (e.g. an allergen declared
    on a rejected add_to_cart must still be remembered). Any other exception rolls back.
    Rule for services: never leave a half-done multi-step write before raising AppError; wrap
    such steps in conn.transaction() (place_order does). Services never call commit() themselves.
    """
    if _pool is None:
        raise RuntimeError("DB pool is not open")
    with _pool.connection() as conn:
        try:
            yield conn
        except AppError:
            conn.commit()
            raise


def ping() -> bool:
    """Return True if the database answers a trivial query."""
    if _pool is None:
        return False
    with _pool.connection(timeout=5) as conn:
        return conn.execute("select 1 as ok").fetchone() is not None
