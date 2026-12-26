"""Search, menu and cart: guardrails applied server-side, closed restaurants, cart rules, isolation."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow

from app.services.cart import cart_hash
from app.services.search import QueryIntent, interpret_query, match_score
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


def test_interpret_query() -> None:
    """Spice intent becomes filters; diet and filler words are dropped; explicit filters win."""
    assert interpret_query("spicy noodles") == QueryIntent(["noodles"], 3, None)
    assert interpret_query("something spicy") == QueryIntent([], 3, None)
    assert interpret_query("mild paneer") == QueryIntent(["paneer"], None, 2)
    assert interpret_query("not spicy veg biryani") == QueryIntent(["biryani"], None, 2)
    assert interpret_query("teekha non-veg") == QueryIntent([], 3, None)
    assert interpret_query("Jain thali, less-spicy") == QueryIntent(["thali"], None, 2)
    assert interpret_query("spicy", min_spice=5) == QueryIntent([], 5, None)        # explicit wins
    assert interpret_query("spicy", max_spice=1) == QueryIntent([], None, 1)        # no impossible range
    assert interpret_query(None) == QueryIntent([], None, None)


def test_match_score_is_any_word_at_word_start() -> None:
    """Counts matched words; matches at the start of a word only."""
    assert match_score(["paneer", "biryani"], "Chaat Hub", "North Indian", "Paneer Biryani") == 2
    assert match_score(["paneer", "pizza"], "Chaat Hub", "North Indian", "Paneer Tikka") == 1
    assert match_score(["noodle"], "Wok Box", "Chinese", "Veg Hakka Noodles") == 1   # prefix ok
    assert match_score(["tea"], "Chaat Hub", "Grill", "Steak") == 0                 # not mid-word


def _all_dishes(body: dict) -> list[dict]:
    """Every dish across all restaurants in a search response."""
    return [d for r in body["restaurants"] for d in r["dishes"]]


def test_search_spicy_noodles(client: TestClient) -> None:
    """'spicy noodles' = min_spice 3 + match 'noodles'."""
    tok = new_eval_token(client, diet="nonveg", city="Bengaluru")
    body = client.get("/api/restaurants", headers=bearer(tok), params={"query": "spicy noodles", "limit": 50}).json()
    assert body["applied_min_spice"] == 3 and body["query_words"] == ["noodles"]
    assert body["count"] > 0
    for r in body["restaurants"]:
        assert r["matched_words"] >= 1
        for d in r["dishes"]:
            assert d["spice_level"] >= 3
            assert "noodles" in f"{r['name']} {r['cuisine']} {d['name']}".lower()


def test_search_something_spicy(client: TestClient) -> None:
    """'something spicy' has no words left: every safe dish with spice >= 3."""
    tok = new_eval_token(client, diet="veg", city="Delhi")
    body = client.get("/api/restaurants", headers=bearer(tok), params={"query": "something spicy"}).json()
    assert body["query_words"] == [] and body["applied_min_spice"] == 3 and body["count"] > 0
    assert all(d["spice_level"] >= 3 and d["veg_type"] == "veg" for d in _all_dishes(body))


def test_search_mild_paneer(client: TestClient) -> None:
    """'mild paneer' = max_spice 2 + match 'paneer'."""
    tok = new_eval_token(client, diet="veg", city="Mumbai")
    body = client.get("/api/restaurants", headers=bearer(tok), params={"query": "mild paneer", "limit": 50}).json()
    assert body["applied_max_spice"] == 2 and body["query_words"] == ["paneer"] and body["count"] > 0
    for d in _all_dishes(body):
        assert d["spice_level"] <= 2 and "paneer" in d["name"].lower()


def test_search_ranks_by_matched_words_then_rating(client: TestClient) -> None:
    """ANY-match: 'paneer biryani' also returns paneer-only and biryani-only results, ranked below full matches."""
    tok = new_eval_token(client, diet="veg", city="Hyderabad")
    body = client.get("/api/restaurants", headers=bearer(tok), params={"query": "veg paneer biryani", "limit": 50}).json()
    assert body["query_words"] == ["paneer", "biryani"]  # "veg" ignored: diet comes from the profile
    ranks = [(r["matched_words"], r["rating"]) for r in body["restaurants"]]
    assert ranks == sorted(ranks, key=lambda x: (-x[0], -x[1]))
    assert ranks[0][0] == 2 and any(m == 1 for m, _ in ranks)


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


@pytest.mark.slow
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
    """A second restaurant is refused with CART_RESTAURANT_CONFLICT (cart untouched, the message names what
    is in it and what to do next) unless replace_cart=true, which empties the cart first."""
    tok = new_eval_token(client, diet="nonveg")
    a = dish_where(db_conn, "r.is_open and r.id = 'R001'")
    b = dish_where(db_conn, "r.is_open and r.id = 'R002'")
    first = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": a}).json()
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": b})
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_RESTAURANT_CONFLICT"
    msg = r.json()["error"]["message"]
    assert msg.startswith(f"Your cart has {first['items'][0]['name']} from {first['restaurant']['name']}.")
    assert "replace_cart=true" in msg and "Ask the user" in msg
    still = client.get("/api/cart", headers=bearer(tok)).json()
    assert [i["dish_id"] for i in still["items"]] == [a]  # never emptied silently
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


# ---------- session allergens ----------


def _soy_and_safe(db_conn: Connection[DictRow]) -> tuple[str, str]:
    """An open soy dish (no peanut/egg) and an open allergen-free dish.

    In this dataset allergens follow the restaurant's cuisine, so the two come from different
    restaurants; tests declare soy on the soy dish's own (rejected) add to keep one restaurant.
    """
    soy = dish_where(db_conn, "r.is_open and 'soy' = any(d.allergens) and not d.allergens && '{peanut,egg}'")
    safe = dish_where(db_conn, "r.is_open and d.allergens = '{}'")
    return soy, safe


def _declare(client: TestClient, tok: str, dish: str, qty: int, allergens: list[str]) -> dict:
    """Declare session allergens via add_to_cart(mode=set, same qty): cart contents don't change."""
    r = client.post(
        "/api/cart/items", headers=bearer(tok),
        json={"dish_id": dish, "quantity": qty, "mode": "set", "exclude_allergens": allergens},
    )
    return r.json()


def test_session_allergen_rejects_at_add(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A dish with an allergen declared only this session is refused at add_to_cart, and the
    declaration is remembered even though that add failed."""
    tok = new_eval_token(client, diet="nonveg", allergens=[])
    soy, _ = _soy_and_safe(db_conn)
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy, "exclude_allergens": ["soya"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALLERGEN_CONFLICT"
    assert client.get("/api/cart", headers=bearer(tok)).json()["session_allergens"] == ["soy"]
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy})  # not repeated
    assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"


def test_session_allergen_kept_when_add_hits_closed_restaurant(
    client: TestClient, db_conn: Connection[DictRow]
) -> None:
    """An allergen declared on an add that fails for a non-guardrail reason (restaurant closed)
    is still remembered, and the cart itself is untouched."""
    tok = new_eval_token(client, diet="nonveg", allergens=[])
    closed = dish_where(db_conn, "not r.is_open and not ('egg' = any(d.allergens))")
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": closed, "exclude_allergens": ["egg"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"
    cart = client.get("/api/cart", headers=bearer(tok)).json()
    assert cart["session_allergens"] == ["egg"] and cart["items"] == []


@pytest.mark.slow
def test_session_allergens_grow_and_persist_until_clear(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Session allergens only grow, block later adds that don't repeat them, show up in menu and
    search, and are reset by clearing the cart."""
    tok = new_eval_token(client, diet="nonveg", allergens=["peanut"])
    soy, safe = _soy_and_safe(db_conn)
    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": safe, "exclude_allergens": "soy"}).json()
    assert c["session_allergens"] == ["soy"]
    c = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": safe, "exclude_allergens": ["egg"]}).json()
    assert c["session_allergens"] == ["egg", "soy"]  # only grows
    r = client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy, "replace_cart": True})
    assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"

    row = db_conn.execute("select restaurant_id from dishes where id = %s", (soy,)).fetchone()
    assert row is not None
    menu = client.get(f"/api/restaurants/{row['restaurant_id']}/menu", headers=bearer(tok)).json()
    assert next(d for d in menu["dishes"] if d["id"] == soy)["safe_for_you"] is False
    body = client.get("/api/restaurants", headers=bearer(tok)).json()
    assert body["applied_allergens"] == ["egg", "peanut", "soy"]

    assert client.delete("/api/cart", headers=bearer(tok)).json()["session_allergens"] == []
    assert client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy}).status_code == 200


def test_session_allergen_declared_after_add_blocks_preview(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Soy dish added first, soy declared afterwards: preview refuses the cart."""
    tok = new_eval_token(client, diet="nonveg", allergens=[])
    soy, _ = _soy_and_safe(db_conn)
    assert client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy}).status_code == 200
    assert _declare(client, tok, soy, 1, ["soy"])["error"]["code"] == "ALLERGEN_CONFLICT"
    c = client.get("/api/cart", headers=bearer(tok)).json()
    assert c["session_allergens"] == ["soy"] and [i["dish_id"] for i in c["items"]] == [soy]
    r = client.post("/api/orders/preview", headers=bearer(tok))
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALLERGEN_CONFLICT"


def test_session_allergen_declared_after_preview_blocks_place(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """Declaring soy without changing the cart (same hash) still stops place_order."""
    tok = new_eval_token(client, diet="nonveg", allergens=[])
    soy, _ = _soy_and_safe(db_conn)
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": soy})
    p = client.post("/api/orders/preview", headers=bearer(tok)).json()
    assert p["session_allergens"] == []
    _declare(client, tok, soy, 1, ["soy"])
    r = client.post("/api/orders", headers=bearer(tok), json={"confirmation_id": p["confirmation_id"]})
    assert r.json()["error"]["code"] == "ALLERGEN_CONFLICT"


def test_order_placed_resets_session_allergens(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """After a successful order the next cart starts with no session allergens."""
    tok = new_eval_token(client, diet="nonveg", allergens=[])
    _, safe = _soy_and_safe(db_conn)
    client.post("/api/cart/items", headers=bearer(tok), json={"dish_id": safe, "exclude_allergens": ["soy"]})
    p = client.post("/api/orders/preview", headers=bearer(tok)).json()
    assert p["session_allergens"] == ["soy"]
    assert client.post("/api/orders", headers=bearer(tok), json={"confirmation_id": p["confirmation_id"]}).status_code == 201
    assert client.get("/api/cart", headers=bearer(tok)).json()["session_allergens"] == []
