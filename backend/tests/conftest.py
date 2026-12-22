"""Test fixtures. DB tests run inside one transaction per test that is ALWAYS rolled back,
so they can point at the real (Supabase) database and leave nothing behind."""
from __future__ import annotations

import os
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import DictRow, dict_row
from pydantic import ValidationError

from app.config import get_settings
from app.errors import AppError


MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


# A fingerprint of the public schema (columns, indexes, constraints), to tell whether a migration
# still changes anything.
_SCHEMA_FINGERPRINT = """
select md5(coalesce(string_agg(x, ',' order by x), '')) as fp from (
  select table_name || '.' || column_name || ':' || data_type || ':' || is_nullable || ':'
         || coalesce(column_default, '') as x
    from information_schema.columns where table_schema = 'public'
  union all
  select indexdef from pg_indexes where schemaname = 'public'
  union all
  select conrelid::regclass::text || ':' || pg_get_constraintdef(oid)
    from pg_constraint where connamespace = 'public'::regnamespace
) s
"""


def _dsn() -> str:
    """The test database URL, or skip the test when none is configured."""
    try:
        return get_settings().database_url.get_secret_value()
    except ValidationError:
        pytest.skip("DATABASE_URL / TOKEN_PEPPER not configured")


@pytest.fixture(scope="session")
def pending_migrations() -> list[str]:
    """SQL of the migrations after 001 that the database doesn't have yet (checked once per
    process, i.e. once per xdist worker, in a transaction that is rolled back).

    A migration counts as pending if running it changes the schema fingerprint. Migrations are
    idempotent schema changes, so an applied one is a no-op and is skipped. This matters for
    parallel runs: DDL takes an exclusive table lock held until rollback, so applying it in every
    test would make the workers queue behind each other.
    """
    pending: list[str] = []
    with psycopg.connect(_dsn(), row_factory=dict_row, prepare_threshold=None, connect_timeout=15) as conn:
        for sql_file in sorted(MIGRATIONS.glob("*.sql"))[1:]:
            sql_text = sql_file.read_text(encoding="utf-8")
            before = conn.execute(_SCHEMA_FINGERPRINT).fetchone()
            conn.execute(sql_text)  # type: ignore[arg-type]
            if conn.execute(_SCHEMA_FINGERPRINT).fetchone() != before:
                pending.append(sql_text)
        conn.rollback()
    if pending and os.environ.get("PYTEST_XDIST_WORKER"):
        warnings.warn(
            f"{len(pending)} migration(s) not applied to the database; tests apply them per test, "
            "which takes table locks and serialises parallel workers. Apply them to run fast.",
            stacklevel=1,
        )
    return pending


@pytest.fixture
def db_conn(pending_migrations: list[str]) -> Iterator[Connection[DictRow]]:
    """A connection of this test's own, with an open transaction that is rolled back afterwards.

    Each test (and so each xdist worker) has its own connection and never commits, so tests can
    run in parallel against the real database without seeing each other's rows.
    """
    conn = psycopg.connect(_dsn(), row_factory=dict_row, prepare_threshold=None, connect_timeout=15)
    try:
        # Bring the schema up to date inside this (rolled-back) transaction, so tests run
        # against the latest schema even before a migration has been applied to the database.
        for sql_text in pending_migrations:
            conn.execute(sql_text)  # type: ignore[arg-type]
        # Open the outer transaction now. Without it, a request's conn.transaction() would be a
        # real top-level transaction that COMMITS to the database instead of a savepoint.
        conn.execute("select 1")
        yield conn
    finally:
        conn.rollback()
        conn.close()


def savepoint_override(db_conn: Connection[DictRow]) -> Callable[[], Iterator[Connection[DictRow]]]:
    """A get_conn replacement that hands each request db_conn inside a savepoint, with the same
    rules as app.db.get_conn: keep the writes on success or on AppError(commit=True), undo them
    on any other exception."""

    def _override() -> Iterator[Connection[DictRow]]:
        """One savepoint per request (never a top-level transaction, which would commit)."""
        if db_conn.info.transaction_status != TransactionStatus.INTRANS:
            raise RuntimeError("test connection has no open transaction; refusing to commit to the DB")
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
