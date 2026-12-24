"""The demo login (demo only, its password is public in the README): a Hyderabad vegetarian with a
peanut allergy and a Rs 500 budget, so the biryani demo works and the allergy guardrail shows."""
from __future__ import annotations

from uuid import UUID

from psycopg import Connection
from psycopg.rows import DictRow

from app.auth.passwords import hash_password
from app.models import ProfileUpdate
from app.services import users

DEMO_EMAIL = "demo@twiggygenie.example.com"
DEMO_PASSWORD = "genie-demo-2026"
DEMO_PROFILE = ProfileUpdate(
    name="Demo Diner", diet="veg", allergens=["peanut"], city="Hyderabad",
    address_line="Road No. 12, Banjara Hills, Hyderabad", default_budget=500,
)


def ensure_demo_user(conn: Connection[DictRow]) -> tuple[UUID, bool]:
    """Create the demo user, or reset its password and profile if it exists. Returns (id, created)."""
    row = conn.execute("select id from users where email = %s", (DEMO_EMAIL,)).fetchone()
    if row is None:
        user_id, _ = users.signup(conn, DEMO_EMAIL, DEMO_PASSWORD, DEMO_PROFILE.name)
        created = True
    else:
        user_id, created = row["id"], False
        conn.execute("update users set password_hash = %s where id = %s", (hash_password(DEMO_PASSWORD), user_id))
    users.update_profile(conn, user_id, DEMO_PROFILE)
    return user_id, created
