"""Delivery ETA: travel time from haversine distance plus a fixed buffer plus the slowest dish."""
from __future__ import annotations

import math

from app.config import EARTH_RADIUS_KM, ETA_BUFFER_MIN, TRAVEL_MIN_PER_KM


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two points in kilometres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float) -> float:
    """Minutes on the road for a distance (before the buffer)."""
    return distance_km * TRAVEL_MIN_PER_KM


def eta_minutes(distance_km: float, max_prep_minutes: int) -> int:
    """ceil(distance x TRAVEL_MIN_PER_KM + ETA_BUFFER_MIN + slowest dish's prep). Dishes cook in parallel."""
    if distance_km < 0 or max_prep_minutes < 0:
        raise ValueError("distance and prep must be non-negative")
    return math.ceil(travel_minutes(distance_km) + ETA_BUFFER_MIN + max_prep_minutes)
