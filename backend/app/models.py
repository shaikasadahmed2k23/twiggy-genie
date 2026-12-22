"""Domain models shared by REST routers and (later) MCP tools."""
from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]


class Profile(BaseModel):
    """A user's profile: the source of truth for diet, allergens and delivery address."""

    user_id: UUID
    email: str | None
    name: str
    is_eval_user: bool
    diet: Diet
    allergens: list[str]
    city: str
    address_line: str
    lat: float | None
    lng: float | None
    default_budget: int
    updated_at: datetime


class ProfileUpdate(BaseModel):
    """PUT /api/profile body. Every field is optional; omitted or null fields are left alone.

    extra="forbid": a body that tries to name another user (e.g. "user_id") is rejected.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=80)
    diet: Diet | None = None
    allergens: list[str] | None = Field(None, max_length=20)
    city: str | None = Field(None, min_length=1, max_length=60)
    address_line: str | None = Field(None, max_length=300)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)
    default_budget: int | None = Field(None, gt=0, le=100_000)
