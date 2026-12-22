"""Lazy, time-based order lifecycle. Status is a function of placed_at and the clock.

There is no background worker: whenever an order is read, its status is advanced to whatever
it should be by now and any missing order_events are back-filled with their scheduled times.
This survives hosts that sleep or restart.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app import clock
from app.config import STATUS_OFFSETS_SECONDS

LIFECYCLE: tuple[str, ...] = tuple(s for s, _ in STATUS_OFFSETS_SECONDS)


def timeline(placed_at: datetime, now: datetime) -> list[tuple[str, datetime]]:
    """Every status reached by `now`, with the time it was reached (always starts with PLACED)."""
    return [
        (status, placed_at + timedelta(seconds=offset))
        for status, offset in STATUS_OFFSETS_SECONDS
        if placed_at + timedelta(seconds=offset) <= now or offset == 0
    ]


def simulated_delivery_at(placed_at: datetime) -> datetime:
    """When the timeline reaches DELIVERED for an order placed at placed_at."""
    return placed_at + timedelta(seconds=dict(STATUS_OFFSETS_SECONDS)["DELIVERED"])


def status_at(placed_at: datetime, now: datetime) -> str:
    """The status an order should have at `now`."""
    return timeline(placed_at, now)[-1][0]


def advance(conn: Connection[DictRow], user_id: UUID, order_id: UUID) -> str | None:
    """Bring one of the caller's orders up to date; returns its status, or None if not theirs.

    Locks the order row so concurrent reads can't write duplicate events.
    """
    row = conn.execute(
        "select status, placed_at from orders where id = %s and user_id = %s for update", (order_id, user_id)
    ).fetchone()
    if row is None:
        return None
    stored: str = row["status"]
    if stored not in LIFECYCLE:  # CANCELLED is terminal
        return stored

    now = clock.now()
    reached = timeline(row["placed_at"], now)
    target = reached[-1][0]
    if LIFECYCLE.index(target) <= LIFECYCLE.index(stored):
        return stored

    have = {r["status"] for r in conn.execute("select status from order_events where order_id = %s", (order_id,))}
    missing = [(order_id, s, at) for s, at in reached if s not in have]
    if missing:
        with conn.cursor() as cur:
            cur.executemany("insert into order_events (order_id, status, at) values (%s, %s, %s)", missing)
    conn.execute("update orders set status = %s, updated_at = %s where id = %s", (target, now, order_id))
    return target
