"""Users, auth flows and profiles. Every profile query is keyed by the authenticated user_id."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor, sql
from psycopg.rows import DictRow

from app.auth.passwords import hash_password, verify_password
from app.auth.tokens import issue_token
from app.config import (
    ALLERGEN_ALIASES,
    CITY_ALIASES,
    CITY_CENTRES,
    DEFAULT_BUDGET,
    DEFAULT_CITY,
    EVAL_TOKEN_TTL_HOURS,
    WEB_TOKEN_TTL_HOURS,
)
from app.errors import AppError
from app.models import Diet, Profile, ProfileUpdate

# ---------- pure helpers (unit-tested without a DB) ----------


def normalize_allergens(raw: list[str]) -> list[str]:
    """Lower-case, map aliases to dataset values ("nuts" -> peanut + tree_nut), dedupe, sort.

    Unknown values are kept (normalised) rather than dropped: no dish carries them, so they
    block nothing, but silently discarding something a user is allergic to would be worse.
    """
    out: set[str] = set()
    for item in raw:
        key = " ".join(item.strip().lower().replace("-", " ").split())
        if not key:
            continue
        out.update(ALLERGEN_ALIASES.get(key, (key.replace(" ", "_"),)))
    return sorted(out)


def normalize_city(raw: str) -> str:
    """Map a city name case-insensitively to its dataset spelling; unknown names are kept as typed."""
    key = raw.strip().lower()
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    for city in CITY_CENTRES:
        if city.lower() == key:
            return city
    return raw.strip()


def city_centre(city: str) -> tuple[float | None, float | None]:
    """Default delivery coordinates for a city, or (None, None) if we don't know it."""
    return CITY_CENTRES.get(city, (None, None))


def delivery_point(profile: Profile, fallback_city: str) -> tuple[float, float]:
    """Where the food goes: the profile's coordinates, else the profile city's centre,
    else the centre of fallback_city (the restaurant's city), else that city's first-listed centre."""
    if profile.lat is not None and profile.lng is not None:
        return profile.lat, profile.lng
    for city in (profile.city, fallback_city):
        if city in CITY_CENTRES:
            return CITY_CENTRES[city]
    return CITY_CENTRES[DEFAULT_CITY]


# ---------- user creation & auth flows ----------


def _create_user(
    conn: Connection[DictRow],
    *,
    email: str | None,
    password_hash: str | None,
    name: str,
    is_eval_user: bool,
    diet: Diet,
    allergens: list[str],
    city: str,
    budget: int,
) -> UUID | None:
    """Insert a user and their profile; returns None if the email is already taken."""
    row = conn.execute(
        """
        insert into users (email, password_hash, name, is_eval_user)
        values (%s, %s, %s, %s)
        on conflict (email) do nothing
        returning id
        """,
        (email, password_hash, name, is_eval_user),
    ).fetchone()
    if row is None:
        return None
    user_id: UUID = row["id"]
    lat, lng = city_centre(city)
    conn.execute(
        """
        insert into user_profiles (user_id, diet, allergens, city, address_line, lat, lng, default_budget)
        values (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (user_id, diet, allergens, city, f"{city} city centre" if lat is not None else "", lat, lng, budget),
    )
    return user_id


def signup(conn: Connection[DictRow], email: str, password: str, name: str | None) -> tuple[UUID, str]:
    """Create a normal user with a default profile; returns (user_id, web token)."""
    user_id = _create_user(
        conn,
        email=email.strip().lower(),
        password_hash=hash_password(password),
        name=(name or "").strip() or "Twiggy user",
        is_eval_user=False,
        diet="nonveg",
        allergens=[],
        city=DEFAULT_CITY,
        budget=DEFAULT_BUDGET,
    )
    if user_id is None:
        raise AppError("EMAIL_TAKEN", "An account with this email already exists", status=409)
    return user_id, issue_token(conn, user_id, "web", WEB_TOKEN_TTL_HOURS)


def login(conn: Connection[DictRow], email: str, password: str) -> tuple[UUID, str]:
    """Check credentials and issue a fresh web token; same error for unknown email and bad password."""
    row = conn.execute(
        "select id, password_hash from users where email = %s", (email.strip().lower(),)
    ).fetchone()
    if not verify_password(password, row["password_hash"] if row else None) or row is None:
        raise AppError("INVALID_CREDENTIALS", "Email or password is incorrect", status=401)
    return row["id"], issue_token(conn, row["id"], "web", WEB_TOKEN_TTL_HOURS)


def create_eval_user(
    conn: Connection[DictRow], diet: Diet, allergens: list[str], city: str, budget: int
) -> str:
    """Contract: create a fresh user with exactly this profile and return an MCP-usable token."""
    norm_city = normalize_city(city)
    user_id = _create_user(
        conn,
        email=None,
        password_hash=None,
        name="Eval user",
        is_eval_user=True,
        diet=diet,
        allergens=normalize_allergens(allergens),
        city=norm_city,
        budget=budget,
    )
    assert user_id is not None  # email is null, so there is no unique conflict
    return issue_token(conn, user_id, "eval", EVAL_TOKEN_TTL_HOURS)


# ---------- profile ----------

_PROFILE_SQL = """
select u.id as user_id, u.email, u.name, u.is_eval_user,
       p.diet, p.allergens, p.city, p.address_line, p.lat, p.lng, p.default_budget, p.updated_at
from users u join user_profiles p on p.user_id = u.id
where u.id = %s
"""

_PROFILE_COLUMNS = ("diet", "allergens", "city", "address_line", "lat", "lng", "default_budget")


def get_profile(conn: Connection[DictRow], user_id: UUID) -> Profile:
    """Return the profile of user_id (the authenticated caller, never a client-supplied id)."""
    return profile_from_row(conn.execute(_PROFILE_SQL, (user_id,)).fetchone())


def profile_cursor(conn: Connection[DictRow], user_id: UUID) -> Cursor[DictRow]:
    """The profile query, not yet fetched (to send it in a pipeline with others)."""
    return conn.execute(_PROFILE_SQL, (user_id,))


def profile_from_row(row: DictRow | None) -> Profile:
    """A fetched profile row as a Profile, or NOT_FOUND."""
    if row is None:
        raise AppError("NOT_FOUND", "Profile not found", status=404)
    return Profile(**row)


def update_profile(conn: Connection[DictRow], user_id: UUID, update: ProfileUpdate) -> Profile:
    """Apply the provided fields to user_id's profile and return the new profile."""
    changes: dict[str, Any] = {k: v for k, v in update.model_dump(exclude_unset=True).items() if v is not None}
    if "allergens" in changes:
        changes["allergens"] = normalize_allergens(changes["allergens"])
    if "city" in changes:
        changes["city"] = normalize_city(changes["city"])
        # Moving city without new coordinates: use the new city's centre, never keep old-city coords.
        if "lat" not in changes and "lng" not in changes:
            changes["lat"], changes["lng"] = city_centre(changes["city"])
    if ("lat" in changes) != ("lng" in changes):
        raise AppError("VALIDATION_ERROR", "lat and lng must be set together", status=422)

    name = changes.pop("name", None)
    if name is not None:
        conn.execute("update users set name = %s where id = %s", (name.strip(), user_id))

    cols = [c for c in _PROFILE_COLUMNS if c in changes]
    if cols:
        assignments = sql.SQL(", ").join(
            sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in cols
        )
        conn.execute(
            sql.SQL("update user_profiles set {}, updated_at = now() where user_id = {}").format(
                assignments, sql.Placeholder("user_id")
            ),
            {**{c: changes[c] for c in cols}, "user_id": user_id},
        )
    return get_profile(conn, user_id)
