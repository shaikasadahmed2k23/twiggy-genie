"""Seed restaurants and dishes from the Twiggy dataset into Postgres.

Usage:
    python db/seed.py --data ../data/twiggy_genie_v1
Reads DATABASE_URL from the environment. Safe to re-run (upserts by id).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import psycopg

RESTAURANT_SQL = """
insert into restaurants (id, name, city, cuisine, description, lat, lng, rating,
                         open_hours, is_open, price_band)
values (%(id)s, %(name)s, %(city)s, %(cuisine)s, %(description)s, %(lat)s, %(lng)s,
        %(rating)s, %(open_hours)s, %(is_open)s, %(price_band)s)
on conflict (id) do update set
  name = excluded.name, city = excluded.city, cuisine = excluded.cuisine,
  description = excluded.description, lat = excluded.lat, lng = excluded.lng,
  rating = excluded.rating, open_hours = excluded.open_hours,
  is_open = excluded.is_open, price_band = excluded.price_band
"""

DISH_SQL = """
insert into dishes (id, restaurant_id, name, veg_type, jain_friendly, spice_level,
                    allergens, price, prep_minutes, rating)
values (%(id)s, %(restaurant_id)s, %(name)s, %(veg_type)s, %(jain_friendly)s,
        %(spice_level)s, %(allergens)s, %(price)s, %(prep_minutes)s, %(rating)s)
on conflict (id) do update set
  restaurant_id = excluded.restaurant_id, name = excluded.name,
  veg_type = excluded.veg_type, jain_friendly = excluded.jain_friendly,
  spice_level = excluded.spice_level, allergens = excluded.allergens,
  price = excluded.price, prep_minutes = excluded.prep_minutes, rating = excluded.rating
"""


def load(path: Path) -> list[dict]:
    """Read a JSON array file."""
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def seed(data_dir: Path, dsn: str) -> None:
    """Upsert all restaurants, then all dishes, in one transaction."""
    restaurants = load(data_dir / "restaurants.json")
    dishes = load(data_dir / "dishes.json")
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.executemany(RESTAURANT_SQL, restaurants)
        cur.executemany(DISH_SQL, dishes)
        cur.execute("select count(*) from restaurants")
        n_r = cur.fetchone()[0]
        cur.execute("select count(*) from dishes")
        n_d = cur.fetchone()[0]
    print(f"Seeded {n_r} restaurants and {n_d} dishes.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="folder with restaurants.json and dishes.json")
    args = parser.parse_args()
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL is not set")
    seed(args.data, dsn)


if __name__ == "__main__":
    main()
