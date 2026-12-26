"""Typed input and output models of the 8 MCP tools.

Inputs reuse the REST models where they exist (so both paths validate the same way) and add the
MCP-only ones. Outputs are the shared domain models in app.models. No input carries a user id,
email or address: the caller comes from the bearer token, the address from the profile.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.models import (
    AddToCartIn,
    CartView,
    Menu,
    Order,
    OrderPreview,
    PlaceOrderIn,
    PreviewOrderIn,
    SearchParams,
    SearchResult,
    SessionChecksIn,
)

__all__ = [
    "AddToCartIn", "CancelOrderIn", "CartView", "GetMenuIn", "Menu", "NoInput", "Order", "OrderPreview",
    "PlaceOrderIn", "PreviewOrderIn", "SearchParams", "SearchResult", "SessionChecksIn", "TrackOrderIn",
]


class NoInput(BaseModel):
    """Tools that act on the caller's own cart take no arguments."""

    model_config = ConfigDict(extra="forbid")


class GetMenuIn(BaseModel):
    """get_menu input."""

    model_config = ConfigDict(extra="forbid")

    restaurant_id: str = Field(
        min_length=1, max_length=20, description="Restaurant id from search_restaurants, e.g. R001"
    )


class TrackOrderIn(BaseModel):
    """track_order input."""

    model_config = ConfigDict(extra="forbid")

    order_id: str | None = Field(
        None, max_length=64,
        description="Order id returned by place_order. Leave out to track the user's most recent order.",
    )


class CancelOrderIn(BaseModel):
    """cancel_order input."""

    model_config = ConfigDict(extra="forbid")

    order_id: str = Field(min_length=1, max_length=64, description="Order id returned by place_order")
