"""Eval token contract, 401 on bad tokens, signup/login, and per-user profile isolation."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from psycopg import Connection
from psycopg.rows import DictRow

from app.auth.tokens import hash_token
from app.services.users import normalize_allergens, normalize_city
from tests.conftest import bearer, new_eval_token

# ---------- POST /api/eval/token ----------


def test_eval_token_creates_user_with_exact_profile(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """The contract body creates a fresh eval user whose profile matches it; response is {"token"}."""
    r = client.post(
        "/api/eval/token",
        json={"diet": "jain", "allergens": ["peanut", "Dairy"], "city": "Mumbai", "budget": 800},
    )
    assert r.status_code == 200
    assert set(r.json()) == {"token"}
    token = r.json()["token"]

    p = client.get("/api/profile", headers=bearer(token))
    assert p.status_code == 200
    prof = p.json()
    assert prof["diet"] == "jain"
    assert prof["allergens"] == ["dairy", "peanut"]
    assert prof["city"] == "Mumbai"
    assert prof["default_budget"] == 800
    assert prof["is_eval_user"] is True
    assert prof["lat"] is not None and prof["lng"] is not None  # delivery location set from city

    # Only the peppered hash is stored, never the token itself.
    row = db_conn.execute(
        "select kind, token_hash from api_tokens where user_id = %s", (prof["user_id"],)
    ).fetchone()
    assert row is not None
    assert row["kind"] == "eval"
    assert row["token_hash"] == hash_token(token) != token


def test_eval_token_every_call_is_a_new_user(client: TestClient) -> None:
    """Two calls with the same body give two different users."""
    a, b = new_eval_token(client), new_eval_token(client)
    assert a != b
    ida = client.get("/api/profile", headers=bearer(a)).json()["user_id"]
    idb = client.get("/api/profile", headers=bearer(b)).json()["user_id"]
    assert ida != idb


def test_eval_token_rejects_unknown_diet(client: TestClient) -> None:
    """Invalid diet is a 422 in the standard error shape."""
    r = client.post("/api/eval/token", json={"diet": "pescatarian", "allergens": [], "city": "Pune", "budget": 500})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


# ---------- 401 ----------


def test_bad_token_gets_401(client: TestClient) -> None:
    """A made-up token is rejected with 401 and the standard error shape."""
    r = client.get("/api/profile", headers=bearer("tg_not-a-real-token"))
    assert r.status_code == 401
    assert r.json() == {"error": {"code": "UNAUTHORIZED", "message": "Invalid or expired token"}}


def test_missing_token_gets_401(client: TestClient) -> None:
    """No Authorization header is a 401, not a 403."""
    r = client.get("/api/profile")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "UNAUTHORIZED"


def test_expired_and_revoked_tokens_get_401(client: TestClient, db_conn: Connection[DictRow]) -> None:
    """A token stops working once it is past expires_at or revoked."""
    expired, revoked = new_eval_token(client), new_eval_token(client)
    db_conn.execute("update api_tokens set expires_at = now() - interval '1 minute' where token_hash = %s", (hash_token(expired),))
    db_conn.execute("update api_tokens set revoked_at = now() where token_hash = %s", (hash_token(revoked),))
    assert client.get("/api/profile", headers=bearer(expired)).status_code == 401
    assert client.get("/api/profile", headers=bearer(revoked)).status_code == 401


# ---------- signup / login ----------


def test_signup_login_roundtrip(client: TestClient) -> None:
    """Signup returns a working token; login works; wrong password and duplicate email fail."""
    creds = {"email": "Asha.Test@Example.com", "password": "correct horse 42"}
    s = client.post("/api/auth/signup", json={**creds, "name": "Asha"})
    assert s.status_code == 201
    assert client.get("/api/profile", headers=bearer(s.json()["token"])).json()["email"] == "asha.test@example.com"

    assert client.post("/api/auth/signup", json=creds).json()["error"]["code"] == "EMAIL_TAKEN"
    ok = client.post("/api/auth/login", json={**creds, "email": "asha.test@example.com"})
    assert ok.status_code == 200 and ok.json()["user_id"] == s.json()["user_id"]

    bad = client.post("/api/auth/login", json={**creds, "password": "wrong password"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "INVALID_CREDENTIALS"
    nobody = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "whatever1"})
    assert nobody.json()["error"]["code"] == "INVALID_CREDENTIALS"  # same answer: no account enumeration


# ---------- isolation ----------


def test_user_a_cannot_read_or_change_user_b_profile(client: TestClient) -> None:
    """Profile endpoints only ever act on the token's owner, whatever the request says."""
    tok_a = new_eval_token(client, diet="nonveg", allergens=[], city="Delhi")
    tok_b = new_eval_token(client, diet="jain", allergens=["peanut"], city="Chennai")
    b_before = client.get("/api/profile", headers=bearer(tok_b)).json()
    b_id = b_before["user_id"]

    # A's token always returns A's profile, even when B's id is passed in.
    a = client.get("/api/profile", headers=bearer(tok_a)).json()
    assert a["user_id"] != b_id and a["city"] == "Delhi"
    smuggled = client.get(f"/api/profile?user_id={b_id}", headers=bearer(tok_a)).json()
    assert smuggled["user_id"] == a["user_id"]

    # A cannot target B through the body: extra fields are rejected outright...
    r = client.put("/api/profile", headers=bearer(tok_a), json={"user_id": b_id, "diet": "veg"})
    assert r.status_code == 422
    # ...and a normal update by A changes only A.
    r = client.put("/api/profile", headers=bearer(tok_a), json={"diet": "veg", "allergens": ["nuts"]})
    assert r.status_code == 200 and r.json()["diet"] == "veg"
    assert client.get("/api/profile", headers=bearer(tok_b)).json() == b_before


# ---------- pure helpers & health ----------


def test_normalize_allergens_is_conservative() -> None:
    """Aliases map to dataset values; ambiguous 'nuts' blocks both nut types; unknowns kept."""
    assert normalize_allergens(["Peanuts", " milk ", "nuts", "Sesame", ""]) == ["dairy", "peanut", "sesame", "tree_nut"]
    assert normalize_allergens(["tree-nut", "tree_nut"]) == ["tree_nut"]


def test_normalize_city() -> None:
    """City names map to the dataset spelling."""
    assert normalize_city(" bangalore ") == "Bengaluru"
    assert normalize_city("MUMBAI") == "Mumbai"


def test_health(client: TestClient) -> None:
    """/health answers 200 even without a pool (db reported as down)."""
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_mcp_token_cache_never_outlives_the_token_and_clears_on_revoke() -> None:
    """The /mcp auth cache keeps a token at most its TTL and never past its own expiry; a revoke
    (forget_cached_tokens) empties it."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from app.auth.tokens import AuthUser, cached_user, forget_cached_tokens, remember_user

    live = AuthUser(id=uuid4(), email=None, is_eval_user=True, token_expires_at=datetime.now(UTC) + timedelta(hours=1))
    expired = AuthUser(id=uuid4(), email=None, is_eval_user=True, token_expires_at=datetime.now(UTC) - timedelta(seconds=1))
    remember_user("tg_live", live, 30)
    remember_user("tg_expired", expired, 30)
    remember_user("tg_off", live, 0)
    assert cached_user("tg_live") == live
    assert cached_user("tg_expired") is None and cached_user("tg_off") is None
    forget_cached_tokens()
    assert cached_user("tg_live") is None


def test_eval_token_is_rate_limited_per_ip(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """300 eval tokens a minute per IP (graders call it a lot); over that, 429 RATE_LIMITED with
    Retry-After, and another IP is not affected. The mechanism is checked with a limit of 3."""
    from app import ratelimit

    assert ratelimit.EVAL_TOKEN_PER_IP.limit == 300
    monkeypatch.setattr(ratelimit, "EVAL_TOKEN_PER_IP", ratelimit.Rule("eval_token_ip", 3))
    body = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}
    me = {"x-forwarded-for": "203.0.113.7"}
    for _ in range(3):
        assert client.post("/api/eval/token", json=body, headers=me).status_code == 200
    r = client.post("/api/eval/token", json=body, headers=me)
    assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"
    assert int(r.headers["retry-after"]) >= 1
    assert client.post("/api/eval/token", json=body, headers={"x-forwarded-for": "198.51.100.2"}).status_code == 200


def test_login_is_rate_limited_per_email_whatever_the_ip(client: TestClient) -> None:
    """Guessing one account's password from many IPs still stops after 10 tries a minute."""
    for i in range(10):
        r = client.post("/api/auth/login", json={"email": "victim@example.com", "password": "wrong"},
                        headers={"x-forwarded-for": f"192.0.2.{i}"})
        assert r.status_code == 401
    r = client.post("/api/auth/login", json={"email": "Victim@example.com", "password": "wrong"},
                    headers={"x-forwarded-for": "192.0.2.99"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "RATE_LIMITED"
