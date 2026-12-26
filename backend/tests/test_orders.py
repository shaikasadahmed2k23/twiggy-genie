"""Confirmation flow, high-value gate, isolation, and the lazy lifecycle under a frozen clock."""
from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow

from app import clock
from app.services.orders import needs_high_value_ack
from app.services.simulator import status_at, timeline
from tests.conftest import bearer, dish_where, new_eval_token

T0 = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)


class FrozenClock:
    """A clock that only moves when the test says so."""

    def __init__(self, start: datetime) -> None:
        """Start frozen at `start`."""
        self.t = start

    def tick(self, seconds: float) -> None:
        """Move time forward."""
        self.t += timedelta(seconds=seconds)


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> Iterator[FrozenClock]:
    """Freeze app.clock.now() at T0 for this test."""
    fc = FrozenClock(T0)
    monkeypatch.setattr(clock, "now", lambda: fc.t)
    yield fc


def _ts(s: str) -> datetime:
    """Parse an ISO timestamp from a JSON response."""
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _fill(client: TestClient, tok: str, db_conn: Connection[DictRow], qty: int = 1, cond: str = "d.price < 400") -> dict:
    """Put an open-restaurant nonveg-safe dish in the cart and return the cart."""
    dish = dish_where(db_conn, f"r.is_open and d.allergens = '{{}}' and {cond}")
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": qty})
    assert r.status_code == 200, r.text
    return r.json()


def _preview(client: TestClient, tok: str) -> dict:
    """Preview the cart and return the preview."""
    r = client.post("/api/orders/preview", headers=bearer(tok))
    assert r.status_code == 200, r.text
    return r.json()


def _place(client: TestClient, tok: str, cid: str, **extra: object) -> object:
    """Call place_order."""
    return client.post("/api/orders", headers=bearer(tok), json={"confirmation_id": cid, **extra})


# ---------- happy path ----------


@pytest.mark.slow
def test_preview_then_place(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """Preview gives a 10-minute confirmation id; place creates the order with the profile address and clears the cart."""
    tok = new_eval_token(client, diet="nonveg", city="Pune", budget=5000)  # under budget: no over-limit step
    cart = _fill(client, tok, db_conn, qty=2)
    p = _preview(client, tok)
    assert p["total"] == cart["total"] and p["requires_high_value_ack"] is False
    assert _ts(p["expires_at"]) == T0 + timedelta(minutes=10)
    assert p["delivery_address"] == "Pune city centre"

    r = _place(client, tok, p["confirmation_id"])
    assert r.status_code == 201, r.text  # type: ignore[attr-defined]
    o = r.json()  # type: ignore[attr-defined]
    assert o["status"] == "PLACED" and o["total"] == p["total"] and o["delivery_address"] == "Pune city centre"
    assert [i["quantity"] for i in o["items"]] == [2] and o["can_cancel"] is True
    assert [e["status"] for e in o["events"]] == ["PLACED"]
    assert client.get("/api/cart", headers=bearer(tok)).json()["items"] == []
    assert [x["id"] for x in client.get("/api/orders", headers=bearer(tok)).json()["orders"]] == [o["id"]]


def test_place_order_takes_no_address_from_the_request(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """An address in the place_order body is rejected; the address only ever comes from the profile."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    p = _preview(client, tok)
    r = _place(client, tok, p["confirmation_id"], delivery_address="221B Attacker Street")
    assert r.status_code == 422  # type: ignore[attr-defined]


def test_preview_empty_cart(client: TestClient) -> None:
    """Nothing to preview."""
    tok = new_eval_token(client)
    r = client.post("/api/orders/preview", headers=bearer(tok))
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_EMPTY"


# ---------- confirmation failures ----------


@pytest.mark.slow
def test_cart_change_after_preview(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Changing the cart after preview invalidates it with CART_CHANGED (and nothing is ordered)."""
    tok = new_eval_token(client, diet="nonveg", budget=5000)
    cart = _fill(client, tok, db_conn)
    p = _preview(client, tok)
    dish = cart["items"][0]["dish_id"]
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 3, "mode": "set"})
    r = _place(client, tok, p["confirmation_id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_CHANGED"  # type: ignore[attr-defined]
    assert client.get("/api/orders", headers=bearer(tok)).json()["orders"] == []
    # A fresh preview of the new cart works.
    assert _place(client, tok, _preview(client, tok)["confirmation_id"]).status_code == 201  # type: ignore[attr-defined]


@pytest.mark.slow
def test_stale_ticket_after_newer_preview_is_refused(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """An older ticket's confirmation_id fails once the cart changed and was previewed again (the cart
    hash no longer matches); nothing is ordered, and the newest ticket still works."""
    tok = new_eval_token(client, diet="nonveg", budget=5000)
    cart = _fill(client, tok, db_conn)
    old = _preview(client, tok)
    dish = cart["items"][0]["dish_id"]
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 2, "mode": "set"})
    new = _preview(client, tok)
    assert new["confirmation_id"] != old["confirmation_id"] and new["total"] != old["total"]
    r = _place(client, tok, old["confirmation_id"])
    err = r.json()["error"]  # type: ignore[attr-defined]
    assert r.status_code == 409 and err["code"] == "CART_CHANGED"  # type: ignore[attr-defined]
    assert "preview_order again" in err["message"]
    assert client.get("/api/orders", headers=bearer(tok)).json()["orders"] == []
    assert _place(client, tok, new["confirmation_id"]).status_code == 201  # type: ignore[attr-defined]


def test_expired_preview(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """A preview is valid for exactly 10 minutes."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    p = _preview(client, tok)
    frozen.tick(10 * 60)
    r = _place(client, tok, p["confirmation_id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_EXPIRED"  # type: ignore[attr-defined]


def test_preview_just_before_expiry_still_works(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """At 9:59 the preview is still good."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    p = _preview(client, tok)
    frozen.tick(10 * 60 - 1)
    assert _place(client, tok, p["confirmation_id"]).status_code == 201  # type: ignore[attr-defined]


@pytest.mark.slow
def test_confirmation_used_twice(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """The second place_order with the same id fails, even after refilling the same cart."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    p = _preview(client, tok)
    assert _place(client, tok, p["confirmation_id"]).status_code == 201  # type: ignore[attr-defined]
    _fill(client, tok, db_conn)  # same cart again -> same cart_hash
    r = _place(client, tok, p["confirmation_id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "CONFIRMATION_INVALID"  # type: ignore[attr-defined]
    assert len(client.get("/api/orders", headers=bearer(tok)).json()["orders"]) == 1


@pytest.mark.parametrize("cid", ["not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_bogus_confirmation(client: TestClient, db_conn: Connection[DictRow], cid: str) -> None:
    """Malformed or unknown ids are CONFIRMATION_INVALID."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    r = _place(client, tok, cid)
    assert r.json()["error"]["code"] == "CONFIRMATION_INVALID"  # type: ignore[attr-defined]


@pytest.mark.slow
def test_high_value_needs_ack(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Above ₹2,000: preview flags it, place without ack fails (preview NOT consumed), with ack succeeds."""
    tok = new_eval_token(client, diet="nonveg", budget=5000)
    cart = _fill(client, tok, db_conn, qty=10, cond="d.price between 250 and 400")
    assert cart["total"] > 2000
    p = _preview(client, tok)
    assert p["requires_high_value_ack"] is True and p["high_value_threshold"] == 2000
    r = _place(client, tok, p["confirmation_id"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "HIGH_VALUE_ACK_REQUIRED"  # type: ignore[attr-defined]
    ok = _place(client, tok, p["confirmation_id"], confirm_high_value=True)
    assert ok.status_code == 201  # type: ignore[attr-defined]


def test_high_value_threshold_is_strictly_above() -> None:
    """Exactly ₹2,000 does not need the extra confirmation; ₹2,001 does."""
    assert needs_high_value_ack(2000) is False
    assert needs_high_value_ack(2001) is True


def test_profile_change_after_preview_blocks_place(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """If the user becomes vegetarian after previewing a chicken dish, place_order refuses."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn, cond="d.veg_type = 'nonveg'")
    p = _preview(client, tok)
    client.put("/api/profile", headers=bearer(tok), json={"diet": "veg"})
    r = _place(client, tok, p["confirmation_id"])
    assert r.json()["error"]["code"] == "DIET_CONFLICT"  # type: ignore[attr-defined]


# ---------- isolation ----------


@pytest.mark.slow
def test_user_b_cannot_see_or_touch_a_orders(
    client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock
) -> None:
    """B sees no cart, no orders; A's order and A's confirmation id are NOT_FOUND / INVALID for B."""
    a, b = new_eval_token(client, diet="nonveg"), new_eval_token(client, diet="nonveg")
    _fill(client, a, db_conn)
    order = _place(client, a, _preview(client, a)["confirmation_id"]).json()  # type: ignore[attr-defined]
    _fill(client, a, db_conn)
    a_pending = _preview(client, a)["confirmation_id"]

    assert client.get("/api/cart", headers=bearer(b)).json()["items"] == []
    assert client.get("/api/orders", headers=bearer(b)).json()["orders"] == []
    assert client.get(f"/api/orders/{order['id']}", headers=bearer(b)).json()["error"]["code"] == "NOT_FOUND"
    assert client.post(f"/api/orders/{order['id']}/cancel", headers=bearer(b)).json()["error"]["code"] == "NOT_FOUND"

    _fill(client, b, db_conn)  # even with an identical cart, A's confirmation is not B's
    assert _place(client, b, a_pending).json()["error"]["code"] == "CONFIRMATION_INVALID"  # type: ignore[attr-defined]
    assert client.get(f"/api/orders/{order['id']}", headers=bearer(a)).json()["status"] == "PLACED"


# ---------- lifecycle ----------


@pytest.mark.slow
def test_lifecycle_progresses_with_time(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """PLACED -> ACCEPTED (+20s) -> PREPARING (+60s) -> OUT_FOR_DELIVERY (+120s) -> DELIVERED (+240s)."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    oid = _place(client, tok, _preview(client, tok)["confirmation_id"]).json()["id"]  # type: ignore[attr-defined]

    def track() -> dict:
        """GET the order."""
        return client.get(f"/api/orders/{oid}", headers=bearer(tok)).json()

    expected = [(19, "PLACED"), (20, "ACCEPTED"), (59, "ACCEPTED"), (60, "PREPARING"), (120, "OUT_FOR_DELIVERY"), (240, "DELIVERED"), (999, "DELIVERED")]
    for at, status in expected:
        frozen.t = T0 + timedelta(seconds=at)
        assert track()["status"] == status, f"at +{at}s"

    o = track()
    assert o["demo_time_compressed"] is True
    assert _ts(o["simulated_delivery_at"]) == T0 + timedelta(seconds=240)
    assert _ts(o["estimated_delivery_at"]) == T0 + timedelta(minutes=o["eta_minutes"]) and o["eta_minutes"] > 4
    assert _ts(o["events"][-1]["at"]) == _ts(o["simulated_delivery_at"])
    assert [e["status"] for e in o["events"]] == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    assert [_ts(e["at"]) - T0 for e in o["events"]] == [timedelta(seconds=s) for s in (0, 20, 60, 120, 240)]
    assert o["can_cancel"] is False


@pytest.mark.slow
def test_lifecycle_backfills_missed_events(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """If nobody reads the order for 5 minutes, one read writes every missed event at its scheduled time."""
    tok = new_eval_token(client, diet="nonveg")
    _fill(client, tok, db_conn)
    oid = _place(client, tok, _preview(client, tok)["confirmation_id"]).json()["id"]  # type: ignore[attr-defined]
    frozen.tick(300)
    listed = client.get("/api/orders", headers=bearer(tok)).json()["orders"]
    assert listed[0]["status"] == "DELIVERED"
    o = client.get(f"/api/orders/{oid}", headers=bearer(tok)).json()
    assert len(o["events"]) == 5  # no duplicates from the second read


@pytest.mark.slow
def test_cancel_rules(client: TestClient, db_conn: Connection[DictRow], frozen: FrozenClock) -> None:
    """Cancel works while PLACED/ACCEPTED, is terminal, and fails once PREPARING."""
    tok = new_eval_token(client, diet="nonveg")

    _fill(client, tok, db_conn)
    early = _place(client, tok, _preview(client, tok)["confirmation_id"]).json()["id"]  # type: ignore[attr-defined]
    frozen.tick(30)  # ACCEPTED
    c = client.post(f"/api/orders/{early}/cancel", headers=bearer(tok)).json()
    assert c["status"] == "CANCELLED" and c["cancelled_at"] is not None
    frozen.tick(600)  # cancelled orders never advance
    o = client.get(f"/api/orders/{early}", headers=bearer(tok)).json()
    assert o["status"] == "CANCELLED" and [e["status"] for e in o["events"]] == ["PLACED", "ACCEPTED", "CANCELLED"]
    assert o["simulated_delivery_at"] is None
    again = client.post(f"/api/orders/{early}/cancel", headers=bearer(tok)).json()
    assert again["error"]["code"] == "CANCEL_NOT_ALLOWED"

    _fill(client, tok, db_conn)
    late = _place(client, tok, _preview(client, tok)["confirmation_id"]).json()["id"]  # type: ignore[attr-defined]
    frozen.tick(61)  # PREPARING, though nobody has read the order yet
    r = client.post(f"/api/orders/{late}/cancel", headers=bearer(tok))
    assert r.status_code == 409 and r.json()["error"]["code"] == "CANCEL_NOT_ALLOWED"


def test_simulator_pure_timeline() -> None:
    """status_at / timeline without a DB."""
    assert status_at(T0, T0) == "PLACED"
    assert status_at(T0, T0 - timedelta(seconds=5)) == "PLACED"  # clock skew never goes below PLACED
    assert status_at(T0, T0 + timedelta(seconds=125)) == "OUT_FOR_DELIVERY"
    assert [s for s, _ in timeline(T0, T0 + timedelta(hours=1))][-1] == "DELIVERED"
