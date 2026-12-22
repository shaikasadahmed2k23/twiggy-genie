"""Test fixtures. DB tests run inside one transaction per test that is ALWAYS rolled back,
so they can point at the real (Supabase) database and leave nothing behind."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from pydantic import ValidationError

from app.config import get_settings
from app.errors import AppError


MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


@pytest.fixture
def db_conn() -> Iterator[Connection[DictRow]]:
    """A connection with an open transaction that is rolled back after the test."""
    try:
        dsn = get_settings().database_url.get_secret_value()
    except ValidationError:
        pytest.skip("DATABASE_URL / TOKEN_PEPPER not configured")
    conn = psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None, connect_timeout=15)
    try:
        # Migrations after 001 are idempotent; apply them inside this (rolled-back) transaction so
        # tests run against the latest schema even before it has been applied to the database.
        for sql_file in sorted(MIGRATIONS.glob("*.sql"))[1:]:
            conn.execute(sql_file.read_text(encoding="utf-8"))  # type: ignore[arg-type]
        yield conn
    finally:
        conn.rollback()
        conn.close()


def savepoint_override(db_conn: Connection[DictRow]) -> Callable[[], Iterator[Connection[DictRow]]]:
    """A get_conn replacement that hands each request db_conn inside a savepoint, with the same
    rules as app.db.get_conn: keep the writes on success or on AppError(commit=True), undo them
    on any other exception."""

    def _override() -> Iterator[Connection[DictRow]]:
        """One savepoint per request."""
        tx = db_conn.transaction()
        tx.__enter__()
        try:
            yield db_conn
        except AppError as exc:
            if exc.commit:
                tx.__exit__(None, None, None)
            else:
                tx.__exit__(type(exc), exc, exc.__traceback__)
            raise
        except BaseException as exc:
            tx.__exit__(type(exc), exc, exc.__traceback__)
            raise
        tx.__exit__(None, None, None)

    return _override


@pytest.fixture
def client(db_conn: Connection[DictRow]) -> Iterator[TestClient]:
    """TestClient whose requests all share db_conn (no lifespan, so no real pool is opened)."""
    from app.db import get_conn
    from app.main import app

    app.dependency_overrides[get_conn] = savepoint_override(db_conn)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def bearer(token: str) -> dict[str, str]:
    """Authorization header for a token."""
    return {"Authorization": f"Bearer {token}"}


def dish_where(conn: Connection[DictRow], condition: str) -> str:
    """Id of the first dish (by id) matching a SQL condition over dishes d join restaurants r.

    `condition` is a literal written in the test file, never user input.
    """
    row = conn.execute(
        f"select d.id from dishes d join restaurants r on r.id = d.restaurant_id where {condition} order by d.id limit 1"
    ).fetchone()
    assert row is not None, f"no dish matches: {condition}"
    return str(row["id"])


def new_eval_token(client: TestClient, **profile: object) -> str:
    """Call the eval endpoint and return the token."""
    body = {"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
    r = client.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return r.json()["token"]
