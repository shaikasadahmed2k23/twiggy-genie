"""Search, menu and cart: guardrails applied server-side, closed restaurants, cart rules, isolation."""
from __future__ import annotations

from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow

from app.services.cart import cart_hash
from app.services.search import matches_query, query_tokens
from tests.conftest import bearer, dish_where, new_eval_token

# ---------- search ----------


def test_search_always_applies_profile_diet_and_allergens(client: TestClient) -> None:
    """A Jain, peanut-allergic user never sees a non-Jain or peanut dish, whatever the filters."""
    tok = new_eval_token(client, diet="jain", allergens=["peanut"], city="Bengaluru")
    r = client.get("/api/restaurants", headers=bearer(tok), params={"limit": 50, "open_only": "false"})
    assert r.status_code == 200
    body = r.json()
    assert body["city"] == "Bengaluru" and body["applied_diet"] == "jain" and body["applied_allergens"] == ["peanut"]
    assert body["count"] > 0
    for rest in body["restaurants"]:
        assert "untrusted_description" in rest and "description" not in rest
        assert 1 <= len(rest["dishes"]) <= 5
        for d in rest["dishes"]:
            assert d["veg_type"] == "veg" and d["jain_friendly"] is True
            assert "peanut" not in d["allergens"]


def test_search_exclude_allergens_adds_to_profile(client: TestClient) -> None:
    """Session allergens are unioned with the profile's (and accept comma-separated input)."""
    tok = new_eval_token(client, diet="nonveg", allergens=["egg"])
    body = client.get("/api/restaurants", headers=bearer(tok), params={"exclude_allergens": "soy,Dairy"}).json()
    assert body["applied_allergens"] == ["dairy", "egg", "soy"] and body["count"] > 0
    for rest in body["restaurants"]:
        for d in rest["dishes"]:
            assert not {"dairy", "egg", "soy"} & set(d["allergens"])


def test_search_open_only_default_hides_closed(client: TestClient) -> None:
    """Closed restaurants (R013, R091 in Bengaluru) appear only with open_only=false."""
    tok = new_eval_token(client, diet="nonveg", city="Bengaluru")
    default = client.get("/api/restaurants", headers=bearer(tok), params={"limit": 50}).json()
    assert default["count"] > 0 and all(r["is_open"] for r in default["restaurants"])
    everything = client.get("/api/restaurants", headers=bearer(tok), params={"limit": 50, "open_only": False}).json()
    closed = {r["id"] for r in everything["restaurants"] if not r["is_open"]}
    assert {"R013", "R091"} <= closed


def test_search_filters(client: TestClient) -> None:
    """query, max_price, spice and max_eta are all honoured."""
    tok = new_eval_token(client, diet="nonveg", city="Mumbai")
    params = {"query": "biryani", "max_price": 400, "max_spice": 3, "max_eta_minutes": 60, "limit": 50}
    body = client.get("/api/restaurants", headers=bearer(tok), params=params).json()
    assert body["count"] > 0
    for rest in body["restaurants"]:
        assert rest["city"] == "Mumbai"
        for d in rest["dishes"]:
            assert "biryani" in f"{rest['name']} {rest['cuisine']} {d['name']}".lower()
            assert d["price"] <= 400 and d["spice_level"] <= 3 and d["eta_minutes"] <= 60


def test_search_rejects_bad_spice_range(client: TestClient) -> None:
    """min_spice > max_spice is a validation error."""
    tok = new_eval_token(client)
    r = client.get("/api/restaurants", headers=bearer(tok), params={"min_spice": 4, "max_spice": 2})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_query_helpers() -> None:
    """Filler words are dropped; every remaining word must match somewhere."""
    assert query_tokens("I want some Paneer Tikka near me") == ["paneer", "tikka"]
    assert matches_query(["paneer", "north"], "Spice Route", "North Indian", "Paneer Tikka")
    assert not matches_query(["paneer", "pizza"], "Spice Route", "North Indian", "Paneer Tikka")


# ---------- menu ----------


def test_menu_flags_unsafe_dishes(client: TestClient) -> None:
    """Every dish is listed; peanut dishes are flagged for a peanut-allergic user with a reason."""
    tok = new_eval_token(client, diet="nonveg", allergens=["peanut"])
    menu = client.get("/api/restaurants/R001/menu", headers=bearer(tok)).json()
    assert menu["restaurant"]["id"] == "R001" and len(menu["dishes"]) == 25
    assert any("peanut" in d["allergens"] for d in menu["dishes"]), "R001 should have a peanut dish to test with"
    for d in menu["dishes"]:
        if "peanut" in d["allergens"]:
            assert d["safe_for_you"] is False and "peanut" in d["blocked_reason"]
        else:
            assert d["safe_for_you"] is True and d["blocked_reason"] is None
    assert menu["safe_dish_count"] == sum(d["safe_for_you"] for d in menu["dishes"])


def test_menu_unknown_restaurant_404(client: TestClient) -> None:
    """Unknown restaurant id is NOT_FOUND."""
    tok = new_eval_token(client)
    r = client.get("/api/restaurants/R999/menu", headers=bearer(tok))
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


# ---------- cart guardrails ----------


def test_allergen_dish_rejected(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A dish containing the user's allergen can never enter the cart."""
    tok = new_eval_token(client, diet="nonveg", allergens=["peanut"])
    dish = dish_where(db_conn, "'peanut' = any(d.allergens) and r.is_open")
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    assert client.get("/api/cart", headers=bearer(tok)).json()["items"] == []


def test_diet_violation_rejected(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A veg user can't add egg or non-veg; a Jain user can't add non-Jain veg."""
    veg = new_eval_token(client, diet="veg")
    for cond in ("d.veg_type = 'nonveg'", "d.veg_type = 'egg'"):
        r = client.post("/api/cart/items", headers=bearer(veg), json={"dish_id": dish_where(db_conn, cond + " and r.is_open")})
        assert r.json()["error"]["code"] == "DIET_CONFLICT"
    jain = new_eval_token(client, diet="jain")
    dish = dish_where(db_conn, "d.veg_type = 'veg' and not d.jain_friendly and r.is_open")
    assert client.post("/api/cart/items", headers=bearer(jain), json={"dish_id": dish}).json()["error"]["code"] == "DIET_CONFLICT"


def test_closed_restaurant_rejected(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Dishes from a closed restaurant can't be added, even if safe."""
    tok = new_eval_token(client, diet="nonveg")
    dish = dish_where(db_conn, "not r.is_open")
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


def test_unknown_dish_404(client: TestClient) -> None:
    """Unknown dish id is NOT_FOUND."""
    tok = new_eval_token(client)
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": "D9999"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


# ---------- cart behaviour ----------


def test_add_set_remove_and_totals(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """add accumulates, set overwrites ("make it two"), set 0 removes; totals and ETA computed."""
    tok = new_eval_token(client, diet="nonveg", budget=300)
    dish = dish_where(db_conn, "r.is_open and r.city = 'Bengaluru' and d.price between 200 and 300")
    price = db_conn.execute("select price from dishes where id = %s", (dish,)).fetchone()["price"]  # type: ignore[index]

    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish}).json()
    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish.lower(), "quantity": 1}).json()
    assert c["items"][0]["quantity"] == 2 and c["subtotal"] == 2 * price
    assert c["total"] == c["subtotal"] and c["delivery_fee"] == 0
    assert c["eta_minutes"] is not None and c["over_budget"] is True and c["budget"] == 300

    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 1, "mode": "set"}).json()
    assert c["items"][0]["quantity"] == 1 and c["over_budget"] is False

    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 0, "mode": "set"}).json()
    assert c["items"] == [] and c["restaurant"] is None and c["total"] == 0 and c["eta_minutes"] is None


def test_add_mode_rejects_zero_and_over_max(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """quantity 0 only makes sense with mode=set; totals above 50 of one dish are refused."""
    tok = new_eval_token(client, diet="nonveg")
    dish = dish_where(db_conn, "r.is_open")
    assert client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 0}).status_code == 422
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 40})
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish, "quantity": 20})
    assert r.status_code == 422 and r.json()["error"]["code"] == "VALIDATION_ERROR"


def test_cart_different_restaurant(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A second restaurant is refused unless replace_cart=true, which empties the cart first."""
    tok = new_eval_token(client, diet="nonveg")
    a = dish_where(db_conn, "r.is_open and r.id = 'R001'")
    b = dish_where(db_conn, "r.is_open and r.id = 'R002'")
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": a})
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": b})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_DIFFERENT_RESTAURANT"
    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": b, "replace_cart": True}).json()
    assert c["restaurant"]["id"] == "R002" and [i["dish_id"] for i in c["items"]] == [b]


def test_clear_cart(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """DELETE /api/cart empties it."""
    tok = new_eval_token(client, diet="nonveg")
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": dish_where(db_conn, "r.is_open")})
    c = client.delete("/api/cart", headers=bearer(tok)).json()
    assert c["items"] == [] and c["restaurant"] is None


def test_user_b_cannot_see_a_cart(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Carts are per user: B's cart stays empty and B clearing theirs leaves A's alone."""
    a, b = new_eval_token(client, diet="nonveg"), new_eval_token(client, diet="nonveg")
    client.post("/api/cart/items", headers=bearer(a), json={"dish_id": dish_where(db_conn, "r.is_open")})
    assert client.get("/api/cart", headers=bearer(b)).json()["items"] == []
    client.delete("/api/cart", headers=bearer(b))
    assert len(client.get("/api/cart", headers=bearer(a)).json()["items"]) == 1


def test_cart_hash_changes_with_any_change() -> None:
    """Order-insensitive, but sensitive to quantity, dish and restaurant."""
    base = cart_hash("R001", [("D0001", 1), ("D0002", 2)])
    assert base == cart_hash("R001", [("D0002", 2), ("D0001", 1)])
    assert base != cart_hash("R001", [("D0001", 1), ("D0002", 3)])
    assert base != cart_hash("R001", [("D0001", 1)])
    assert base != cart_hash("R002", [("D0001", 1), ("D0002", 2)])
