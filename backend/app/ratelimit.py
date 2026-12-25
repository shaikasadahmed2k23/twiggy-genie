"""Small in-process rate limits for the endpoints that create users or tokens.

Sliding window per (rule, key), kept in memory: enough for one Render instance, and nothing to run.
A limit is checked before any database work. Over the limit: 429 RATE_LIMITED in the one error shape,
with Retry-After.

Client IP: the first X-Forwarded-For entry when present (Render and Vercel put the caller first),
else the socket peer. That header can be forged, so every per-IP rule also has a global cap that
forging can't get around, and login is also limited per email.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from fastapi import Request

from app.errors import AppError


@dataclass(frozen=True)
class Rule:
    """At most `limit` hits per `window` seconds."""

    name: str
    limit: int
    window: float = 60.0


EVAL_TOKEN_PER_IP = Rule("eval_token_ip", 300)  # graders may create many users from one IP
EVAL_TOKEN_GLOBAL = Rule("eval_token_all", 1000)
SIGNUP_PER_IP = Rule("signup_ip", 10)
SIGNUP_GLOBAL = Rule("signup_all", 200)
LOGIN_PER_IP = Rule("login_ip", 20)
LOGIN_PER_EMAIL = Rule("login_email", 10)
LOGIN_GLOBAL = Rule("login_all", 600)

_hits: dict[tuple[str, str], deque[float]] = {}
_lock = Lock()
_MAX_KEYS = 50_000


def client_ip(request: Request) -> str:
    """The caller's IP as best we can tell (see the module note)."""
    forwarded = request.headers.get("x-forwarded-for", "")
    first = forwarded.split(",")[0].strip()
    if first:
        return first[:64]
    return request.client.host if request.client else "unknown"


def hit(rule: Rule, key: str) -> None:
    """Count one request for (rule, key); raise 429 RATE_LIMITED if it is over the limit."""
    now = monotonic()
    with _lock:
        if len(_hits) > _MAX_KEYS:
            _hits.clear()  # crude bound on memory; limits restart rather than grow forever
        q = _hits.setdefault((rule.name, key), deque())
        while q and q[0] <= now - rule.window:
            q.popleft()
        if len(q) >= rule.limit:
            retry = max(1, math.ceil(q[0] + rule.window - now))
            raise AppError("RATE_LIMITED", f"Too many requests. Try again in {retry} s.", status=429,
                           headers={"Retry-After": str(retry)})
        q.append(now)


def reset() -> None:
    """Forget every count (tests)."""
    with _lock:
        _hits.clear()


def limit_eval_token(request: Request) -> None:
    """Dependency: POST /api/eval/token."""
    hit(EVAL_TOKEN_GLOBAL, "*")
    hit(EVAL_TOKEN_PER_IP, client_ip(request))


def limit_signup(request: Request) -> None:
    """Dependency: POST /api/auth/signup."""
    hit(SIGNUP_GLOBAL, "*")
    hit(SIGNUP_PER_IP, client_ip(request))


def limit_login(request: Request, email: str) -> None:
    """POST /api/auth/login (called with the parsed email)."""
    hit(LOGIN_GLOBAL, "*")
    hit(LOGIN_PER_IP, client_ip(request))
    hit(LOGIN_PER_EMAIL, email.strip().lower())
