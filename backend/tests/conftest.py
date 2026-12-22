"""Test fixtures. DB tests run inside one transaction per test that is ALWAYS rolled back,
so they can point at the real (Supabase) database and leave nothing behind."""
from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from pydantic import ValidationError

from app.config import get_settings


@pytest.fixture
def db_conn() -> Iterator[Connection[DictRow]]:
    """A connection with an open transaction that is rolled back after the test."""
    try:
        dsn = get_settings().database_url.get_secret_value()
    except ValidationError:
        pytest.skip("DATABASE_URL / TOKEN_PEPPER not configured")
    conn = psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None, connect_timeout=15)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def client(db_conn: Connection[DictRow]) -> Iterator[TestClient]:
    """TestClient whose requests all share db_conn (no lifespan, so no real pool is opened)."""
    from app.db import get_conn
    from app.main import app

    def _override() -> Iterator[Connection[DictRow]]:
        """Hand every request the test's connection, without committing."""
        yield db_conn

    app.dependency_overrides[get_conn] = _override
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
