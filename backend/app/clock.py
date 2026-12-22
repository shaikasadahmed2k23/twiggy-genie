"""The one source of 'now' for services, so tests can freeze time (monkeypatch app.clock.now).

Services never use the database's now(): inside a transaction it is frozen at transaction start,
and it cannot be controlled from tests.
"""
from __future__ import annotations

from datetime import UTC, datetime


def now() -> datetime:
    """Current time, timezone-aware UTC."""
    return datetime.now(UTC)
