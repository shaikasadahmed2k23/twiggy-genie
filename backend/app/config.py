"""Settings (read from .env) and every tunable constant, in one place."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

# ---------- auth ----------
WEB_TOKEN_TTL_HOURS = 24 * 30   # tokens from signup / login
EVAL_TOKEN_TTL_HOURS = 24 * 7   # tokens from POST /api/eval/token
MCP_TOKEN_TTL_HOURS = 24 * 30   # tokens from POST /api/mcp/token, for the user's own MCP client
TOKEN_BYTES = 32                # entropy of each opaque token (256 bits)
TOKEN_PREFIX = "tg_"            # makes leaked tokens easy to spot in logs and secret scanners
MIN_PASSWORD_LENGTH = 8

# ---------- MCP ----------
LOCAL_MCP_HOSTS = ("localhost", "127.0.0.1", "[::1]")  # always allowed as Host on /mcp

# ---------- Genie agent ----------
# Primary LLM (override with GEMINI_MODEL). gemini-2.5-flash with thinking off: on our key the 3.x
# Flash models answered in 13-120 s or with 503 "high demand", while 2.5 Flash answers in ~1 s.
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"   # fallback LLM (override with GROQ_MODEL)
LLM_TIMEOUT_SECONDS = 30          # per LLM call; a timeout or error on the primary switches to the fallback
LLM_RETRY_MAX_WAIT_SECONDS = 10   # a 429 asking to wait at most this long is retried once, after the wait
# generationConfig.thinkingConfig per Gemini model prefix. Tool routing doesn't need long thinking,
# and thinking tokens are billed as output and add seconds of latency.
GEMINI_THINKING: dict[str, dict[str, object]] = {
    "gemini-2.5-flash": {"thinkingBudget": 0},
    "gemini-3": {"thinkingLevel": "low"},
}
AGENT_MAX_TOOL_CALLS = 8          # per turn; then the agent must stop and reply
AGENT_MAX_LLM_STEPS = 12          # per turn, a backstop against a model that loops without tool calls
AGENT_MCP_TOKEN_TTL_HOURS = 1     # Genie's own server-side mcp token for the user (never sent to the browser)
# /mcp remembers a resolved bearer token this long (saves a DB round trip per MCP request). Revoking
# clears it; a token is never kept past its own expiry. 0 turns the cache off.
MCP_AUTH_CACHE_SECONDS = 30
AGENT_HISTORY_TOOL_TURNS = 2      # earlier turns whose tool calls/results are replayed to the LLM in full
AGENT_TOOL_RESULT_MAX_CHARS = 12_000  # a tool result passed to the LLM / stored is cut to this
# USD per 1M tokens (input, output), paid tier, text. Output includes thinking tokens.
# Gemini 3.x Flash prices double on 2027-01-01 (to 1.50 / 7.50); update this table then.
LLM_PRICES_USD_PER_MTOK: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.6-flash": (0.75, 3.75),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.075, 0.30),
}

# ---------- profile domain ----------
# Allergen values exactly as they appear in the dataset (dishes.allergens).
KNOWN_ALLERGENS: frozenset[str] = frozenset(
    {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
)
# Common ways people write an allergen, mapped to dataset values. Ambiguous words map to
# EVERY allergen they could mean ("nuts" -> peanut + tree_nut), so we err on the safe side.
ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "nut": ("peanut", "tree_nut"),
    "nuts": ("peanut", "tree_nut"),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "tree_nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "wheat": ("gluten",),
    "eggs": ("egg",),
    "soya": ("soy",),
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
}

# City centres (mean of the dataset's restaurant coordinates). Used as the delivery
# location for eval users and for new users until they set an address.
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Bengaluru": (12.9680, 77.5871),
    "Mumbai": (19.0590, 72.8782),
    "Delhi": (28.6225, 77.2146),
    "Hyderabad": (17.3892, 78.4804),
    "Pune": (18.5116, 73.8745),
    "Chennai": (13.0689, 80.2747),
}
CITY_ALIASES: dict[str, str] = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}
DEFAULT_CITY = "Bengaluru"
DEFAULT_BUDGET = 500

# ---------- ETA ----------
# eta = ceil(haversine_km(restaurant, user) * TRAVEL_MIN_PER_KM + ETA_BUFFER_MIN + max prep_minutes)
TRAVEL_MIN_PER_KM = 3     # city traffic: ~20 km/h door to door
ETA_BUFFER_MIN = 5        # rider pickup + handover
EARTH_RADIUS_KM = 6371.0


class Settings(BaseSettings):
    """Secrets and environment-specific values. Never hard-code these."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    database_url: SecretStr
    # Test suite only (separate database). The app itself never reads it.
    test_database_url: SecretStr | None = None
    token_pepper: SecretStr = Field(min_length=16)
    cors_origins: str = "http://localhost:3000"
    # Host names /mcp answers to (DNS-rebinding protection), comma-separated, e.g. the Render host.
    # localhost and 127.0.0.1 are always allowed.
    mcp_allowed_hosts: str = ""
    backend_url: str = "http://localhost:8000"
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    gemini_model: str = DEFAULT_GEMINI_MODEL
    groq_model: str = DEFAULT_GROQ_MODEL
    db_pool_min: int = 3  # warm connections: a turn uses a few at once (auth, tool, call log)
    db_pool_max: int = 10

    @field_validator("token_pepper")
    @classmethod
    def _reject_placeholder_pepper(cls, v: SecretStr) -> SecretStr:
        """Refuse to start with the .env.example placeholder pepper."""
        if v.get_secret_value() == "change-me":
            raise ValueError("TOKEN_PEPPER is still the placeholder; set a long random value")
        return v

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        """MCP_ALLOWED_HOSTS as a list, always with the local hosts first, without duplicates."""
        hosts = [*LOCAL_MCP_HOSTS, *(h.strip().lower() for h in self.mcp_allowed_hosts.split(","))]
        return list(dict.fromkeys(h for h in hosts if h))

    @property
    def cors_origin_list(self) -> list[str]:
        """CORS_ORIGINS as a list (comma-separated in .env)."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    """Load settings once per process."""
    return Settings()  # type: ignore[call-arg]


# ---------- search & cart ----------
SEARCH_DEFAULT_LIMIT = 10
SEARCH_MAX_LIMIT = 50
SEARCH_DISHES_PER_RESTAURANT = 5   # top safe matches returned inline, to save a get_menu call
SPICY_MIN_SPICE = 3                # "spicy" / "hot" / "teekha" in a query means min_spice=3
MILD_MAX_SPICE = 2                 # "mild" / "less spicy" / "not spicy" means max_spice=2
MAX_ITEM_QUANTITY = 50             # matches the cart_items check constraint
DELIVERY_FEE = 0                   # flat; 0 for now so total == subtotal and budget checks are unambiguous

# ---------- orders ----------
PREVIEW_TTL_MINUTES = 10           # a confirmation_id is valid this long
HIGH_VALUE_THRESHOLD = 2000        # totals ABOVE this (rupees) need confirm_high_value=true
ORDER_LIST_LIMIT = 20
ORDER_STREAM_POLL_SECONDS = 2.0    # GET /api/orders/{id}/stream re-reads the (lazily advanced) status this often
ORDER_STREAM_PING_SECONDS = 15.0   # an SSE comment this often keeps proxies from closing a quiet stream
ORDER_STREAM_MAX_SECONDS = 600     # then the stream ends; clients reconnect if the order is still moving

# Lazy, time-based lifecycle: seconds after placed_at at which each status is reached.
STATUS_OFFSETS_SECONDS: tuple[tuple[str, int], ...] = (
    ("PLACED", 0),
    ("ACCEPTED", 20),
    ("PREPARING", 60),
    ("OUT_FOR_DELIVERY", 120),
    ("DELIVERED", 240),
)
CANCELLABLE_STATUSES = frozenset({"PLACED", "ACCEPTED"})
# The lifecycle above runs in demo time (delivered in 4 min) while eta_minutes is the real estimate.
DEMO_TIME_COMPRESSED = True
