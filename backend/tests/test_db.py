"""Transaction policy: a request's writes are rolled back on any error unless the AppError
explicitly opts in with commit=True."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow

import app.db as db
from app.auth.deps import CurrentUser, DbConn
from app.errors import AppError, install_error_handlers
from app.models import ProfileUpdate
from app.services.users import update_profile
from tests.conftest import bearer, new_eval_token, savepoint_override


class _FakeConn:
    """Records commit() calls."""

    def __init__(self, events: list[str]) -> None:
        """Share the event log with the pool."""
        self.events = events

    def commit(self) -> None:
        """Record a commit."""
        self.events.append("commit")


class _FakePool:
    """Mimics ConnectionPool.connection(): commit on clean exit, rollback on exception."""

    def __init__(self) -> None:
        """Start with an empty event log."""
        self.events: list[str] = []

    @contextmanager
    def connection(self) -> Iterator[_FakeConn]:
        """Yield a fake connection and record how the block ended."""
        try:
            yield _FakeConn(self.events)
        except BaseException:
            self.events.append("rollback")
            raise
        self.events.append("commit")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (AppError("NOT_FOUND", "x", status=404), ["rollback"]),
        (AppError("ALLERGEN_CONFLICT", "x", status=409, commit=True), ["commit", "rollback"]),
        (ValueError("boom"), ["rollback"]),
    ],
)
def test_get_conn_rolls_back_unless_opted_in(
    monkeypatch: pytest.MonkeyPatch, exc: Exception, expected: list[str]
) -> None:
    """get_conn commits only for AppError(commit=True); the trailing rollback is then a no-op."""
    pool = _FakePool()
    monkeypatch.setattr(db, "_pool", pool)
    gen = db.get_conn()
    next(gen)
    with pytest.raises(type(exc)):
        gen.throw(exc)
    assert pool.events == expected


def test_get_conn_commits_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """A handler that returns normally commits."""
    pool = _FakePool()
    monkeypatch.setattr(db, "_pool", pool)
    gen = db.get_conn()
    next(gen)
    with pytest.raises(StopIteration):
        next(gen)
    assert pool.events == ["commit"]


def test_write_then_plain_app_error_leaves_nothing(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A service that writes and then raises an ordinary AppError leaves no trace in the DB."""
    tok = new_eval_token(client, diet="veg", budget=500)

    mini = FastAPI()
    install_error_handlers(mini)

    @mini.post("/write-then-fail")
    def _write_then_fail(user: CurrentUser, conn: DbConn) -> None:
        """Change the budget, then fail with a normal domain error."""
        update_profile(conn, user.id, ProfileUpdate(default_budget=1234))
        raise AppError("NOT_FOUND", "something later was missing", status=404)

    mini.dependency_overrides[db.get_conn] = savepoint_override(db_conn)
    r = TestClient(mini).post("/write-then-fail", headers=bearer(tok))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/api/profile", headers=bearer(tok)).json()["default_budget"] == 500
