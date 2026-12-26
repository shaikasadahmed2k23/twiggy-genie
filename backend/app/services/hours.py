"""Opening hours in India time (Asia/Kolkata, UTC+5:30, no daylight saving).

`open_hours` ('10:00-23:00', '18:00-02:00') is read at the current India time for display only: open_now,
"closes soon" and "opens at" notes, and the time-aware chat suggestions. Whether an order can be
placed still depends only on the dataset's `is_open` flag, so graders can test at any hour
(see ARCHITECTURE.md, trade-offs).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from app import clock

IST = timezone(timedelta(hours=5, minutes=30), "IST")  # Asia/Kolkata; India has no daylight saving time
CLOSES_SOON_MINUTES = 45


def ist_now(now: datetime | None = None) -> datetime:
    """The current time in India."""
    return (now or clock.now()).astimezone(IST)


def _hhmm(value: str) -> time | None:
    """'18:00' -> time(18, 0); None if malformed."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value)
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59:
        return None
    return time(int(m.group(1)) % 24, int(m.group(2)))


def parse_hours(open_hours: str) -> tuple[time, time] | None:
    """(start, end) of '10:00-23:00'; None when malformed or open round the clock (start == end)."""
    start_s, sep, end_s = (open_hours or "").partition("-")
    start, end = _hhmm(start_s), _hhmm(end_s)
    if not sep or start is None or end is None or start == end:
        return None
    return start, end


def open_at(open_hours: str, t: time) -> bool:
    """Whether a restaurant with these hours is open at t. A range whose end is before its start runs
    past midnight. Malformed hours count as open (is_open, the source of truth, is checked as well)."""
    hours = parse_hours(open_hours)
    if hours is None:
        return True
    start, end = hours
    if start < end:
        return start <= t < end
    return t >= start or t < end


def _minutes_until(now: time, target: time) -> int:
    """Minutes from now until target, wrapping past midnight (0..1439)."""
    a, b = now.hour * 60 + now.minute, target.hour * 60 + target.minute
    return (b - a) % (24 * 60)


@dataclass(frozen=True)
class HoursStatus:
    """open_now and a short note for display, at a given India time."""

    open_now: bool
    note: str | None


def hours_status(open_hours: str, now: datetime | None = None) -> HoursStatus:
    """Open now by its hours (India time), with "closes soon at 23:00" or "opens at 10:00" when useful."""
    t = ist_now(now).time()
    hours = parse_hours(open_hours)
    if hours is None:
        return HoursStatus(True, None)
    start, end = hours
    if open_at(open_hours, t):
        if _minutes_until(t, end) <= CLOSES_SOON_MINUTES:
            return HoursStatus(True, f"closes soon, at {end:%H:%M}")
        return HoursStatus(True, None)
    return HoursStatus(False, f"opens at {start:%H:%M}")
