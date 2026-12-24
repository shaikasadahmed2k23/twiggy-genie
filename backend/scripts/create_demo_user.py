"""Create (or reset) the demo login used in the README's "Test logins". Demo only.

Usage, from backend/ (writes to the database in DATABASE_URL):
    ../.venv/Scripts/python scripts/create_demo_user.py
Safe to re-run: an existing demo user gets its password and profile reset.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.services.demo import DEMO_EMAIL, DEMO_PROFILE, ensure_demo_user  # noqa: E402


def main() -> None:
    """Run ensure_demo_user in one transaction and say what happened (never prints the DB URL)."""
    dsn = get_settings().database_url.get_secret_value()
    with psycopg.connect(dsn, row_factory=dict_row, prepare_threshold=None) as conn:
        user_id, created = ensure_demo_user(conn)
    print(f"{'Created' if created else 'Reset'} demo user {DEMO_EMAIL} ({user_id}): "
          f"{DEMO_PROFILE.diet}, allergic to {', '.join(DEMO_PROFILE.allergens or [])}, "
          f"{DEMO_PROFILE.city}, budget Rs {DEMO_PROFILE.default_budget}")


if __name__ == "__main__":
    main()
