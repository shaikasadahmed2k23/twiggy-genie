"""POST /api/eval/token: the hidden-test contract. Do not rename the path or fields."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.auth.deps import DbConn
from app.config import DEFAULT_BUDGET, DEFAULT_CITY
from app.models import Diet
from app.ratelimit import limit_eval_token
from app.services import users

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalTokenIn(BaseModel):
    """{"diet": ..., "allergens": [...], "city": "...", "budget": 500}. Unknown extra keys are ignored."""

    model_config = ConfigDict(extra="ignore")

    diet: Diet
    allergens: list[str] = Field(default_factory=list, max_length=20)
    city: str = Field(DEFAULT_CITY, min_length=1, max_length=60)
    budget: int = Field(DEFAULT_BUDGET, gt=0, le=100_000)


class EvalTokenOut(BaseModel):
    """{"token": "..."}: usable as `Authorization: Bearer <token>` on /mcp and /api/*."""

    token: str


@router.post("/token", dependencies=[Depends(limit_eval_token)])
def eval_token(body: EvalTokenIn, conn: DbConn) -> EvalTokenOut:
    """Create a fresh user with this profile and return their bearer token (300 a minute per IP)."""
    return EvalTokenOut(token=users.create_eval_user(conn, body.diet, body.allergens, body.city, body.budget))
