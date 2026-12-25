"""Test fixtures. Tests use ONLY TEST_DATABASE_URL (a separate database) and refuse to start
without it or if it equals DATABASE_URL. Each test also runs in one transaction that is ALWAYS
rolled back, so it leaves nothing behind even in the test database."""
from __future__ import annotations

import os
import random
import time
import warnings
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import psycopg
import pytest
from fastapi.testclient import TestClient
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import DictRow, dict_row
from psycopg.conninfo import conninfo_to_dict
from pydantic import SecretStr, ValidationError

from app.config import get_settings
from app.errors import AppError


MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"
# Transaction-level advisory lock taken before any test-time DDL. Pending migrations take exclusive
# table locks held until rollback; without one lock order across xdist workers, two workers can
# deadlock (one holds carts and wants conversations, the other the reverse).
MIGRATION_LOCK_KEY = 7_405_311_002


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


def _same_database(a: str, b: str) -> bool:
    """True if two Postgres URLs point at the same database (same host, port, db name and user;
    on Supabase's shared pooler hosts the user carries the project ref)."""
    if a.strip() == b.strip():
        return True
    try:
        da, db_ = conninfo_to_dict(a), conninfo_to_dict(b)
    except psycopg.ProgrammingError:
        return False
    keys = ("host", "port", "dbname", "user")
    defaults = {"port": "5432", "dbname": "postgres"}
    return all(str(da.get(k) or defaults.get(k, "")) == str(db_.get(k) or defaults.get(k, "")) for k in keys)


def _test_dsn_or_refuse() -> str:
    """TEST_DATABASE_URL, after checking it is set and is not the production DATABASE_URL.
    Never echoes either URL."""
    try:
        settings = get_settings()
    except ValidationError as exc:
        fields = ", ".join(".".join(str(p) for p in e["loc"]).upper() for e in exc.errors())
        raise pytest.UsageError(f"Settings in .env are invalid or missing: {fields}") from None
    if settings.test_database_url is None or not settings.test_database_url.get_secret_value().strip():
        raise pytest.UsageError(
            "TEST_DATABASE_URL is not set. Tests never run against DATABASE_URL: add TEST_DATABASE_URL "
            "(a separate Supabase project with migrations applied and the dataset seeded) to .env."
        )
    test_url = settings.test_database_url.get_secret_value()
    if _same_database(test_url, settings.database_url.get_secret_value()):
        raise pytest.UsageError(
            "TEST_DATABASE_URL points at the same database as DATABASE_URL. Tests must never touch "
            "the production database: point TEST_DATABASE_URL at a separate test project."
        )
    return test_url


def pytest_configure(config: pytest.Config) -> None:
    """Refuse to run without a separate test database, then make the whole process use it.

    Runs in the controller and in every xdist worker. Repointing the cached settings means that
    even code that reads settings.database_url (e.g. the app's pool) gets the test database.
    """
    global _TEST_DSN
    _TEST_DSN = _test_dsn_or_refuse()
    get_settings().database_url = SecretStr(_TEST_DSN)


_TEST_DSN: str | None = None


def _dsn() -> str:
    """The test database URL (checked in pytest_configure)."""
    if _TEST_DSN is None:
        raise RuntimeError("test database not configured; pytest_configure did not run")
    return _TEST_DSN


CHECK_LOCK_TIMEOUT = "500ms"
CHECK_ATTEMPTS = 40


def _pending_once() -> list[str]:
    """One attempt at finding the pending migrations (rolled back); LockNotAvailable if a table stays
    locked longer than CHECK_LOCK_TIMEOUT."""
    pending: list[str] = []
    with psycopg.connect(_dsn(), row_factory=dict_row, prepare_threshold=None, connect_timeout=15) as conn:
        conn.execute("select pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
        conn.execute(f"set local lock_timeout = '{CHECK_LOCK_TIMEOUT}'")
        for sql_file in sorted(MIGRATIONS.glob("*.sql"))[1:]:
            sql_text = sql_file.read_text(encoding="utf-8")
            before = conn.execute(_SCHEMA_FINGERPRINT).fetchone()
            conn.execute(sql_text)  # type: ignore[arg-type]
            if conn.execute(_SCHEMA_FINGERPRINT).fetchone() != before:
                pending.append(sql_text)
        conn.rollback()
    return pending


@pytest.fixture(scope="session")
def pending_migrations() -> list[str]:
    """SQL of the migrations after 001 that the database doesn't have yet (checked once per
    process, i.e. once per xdist worker, in a transaction that is rolled back).

    A migration counts as pending if running it changes the schema fingerprint. Migrations are
    idempotent schema changes, so an applied one is a no-op and is skipped. This matters for
    parallel runs: DDL takes an exclusive table lock held until rollback, so applying it in every
    test would make the workers queue behind each other.
    """
    # Even a no-op `alter table ... if not exists` takes an exclusive lock. Other workers' tests may
    # already be running and holding locks on those tables, so this check must never be one side of a
    # deadlock: it waits at most CHECK_LOCK_TIMEOUT for any lock (below Postgres' 1 s deadlock_timeout,
    # so it always gives up first), rolls back, and tries again.
    for attempt in range(CHECK_ATTEMPTS):
        try:
            pending = _pending_once()
            break
        except psycopg.errors.LockNotAvailable:
            time.sleep(0.3 + random.random() * (1 + attempt / 4))
    else:
        raise pytest.UsageError("Could not check pending migrations: tables stayed locked. Apply the migrations.")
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
        if pending_migrations:  # held until this test's rollback: test-time DDL runs one test at a time
            conn.execute("select pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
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


# ---------- MCP (async, through the SDK's real Streamable HTTP client) ----------

BASE = "http://testserver"
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def anyio_backend() -> str:
    """Run async tests on asyncio."""
    return "asyncio"


@pytest.fixture(autouse=True)
def _inline_tool_logs_and_no_token_cache(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests share one rolled-back connection, so the MCP call log is written inline (not from a
    background task); the /mcp token cache and the rate limits start empty (each test is its own world)."""
    from app import ratelimit
    from app.auth import tokens
    from app.mcp_server import tools

    monkeypatch.setattr(tools, "LOG_IN_BACKGROUND", False)
    tokens.forget_cached_tokens()
    ratelimit.reset()  # rate limits count per test
    yield
    tokens.forget_cached_tokens()
    ratelimit.reset()


@pytest.fixture
async def http(db_conn: Connection[DictRow], monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx2.AsyncClient]:
    """An HTTP client into the app with a running MCP session manager; REST and MCP share db_conn."""
    from app import db
    from app.main import app
    from app.mcp_server.server import run_session_manager

    monkeypatch.setattr(get_settings(), "mcp_allowed_hosts", "testserver")  # the ASGI test client's Host
    original_get_conn = db.get_conn
    override = savepoint_override(db_conn)
    monkeypatch.setattr(db, "get_conn", override)  # MCP auth, tools and the call log
    app.dependency_overrides[original_get_conn] = override  # REST routes
    try:
        async with run_session_manager():
            transport = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(transport=transport, base_url=BASE) as client:
                yield client
    finally:
        app.dependency_overrides.clear()


async def eval_token(http: httpx2.AsyncClient, **profile: object) -> str:
    """POST /api/eval/token (the contract endpoint) and return the token."""
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 500, **profile}
    r = await http.post("/api/eval/token", json=body)
    assert r.status_code == 200, r.text
    return str(r.json()["token"])


@asynccontextmanager
async def mcp_session(http: httpx2.AsyncClient, token: str) -> AsyncIterator[ClientSession]:
    """An initialized SDK ClientSession on /mcp, authenticated with `token`."""
    from app.main import app

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url=BASE, headers={"Authorization": f"Bearer {token}"}
    ) as client:
        async with streamable_http_client(f"{BASE}/mcp", http_client=client, terminate_on_close=False) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session
