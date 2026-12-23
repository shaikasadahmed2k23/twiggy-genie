"""POST /api/chat (SSE stream of a Genie turn), GET /api/conversations, GET /api/conversations/{id}.

All three need a web login token. Thin: the turn itself is app.agent.genie.run_turn.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials

from app import db
from app.agent import store
from app.agent.genie import AgentEvent, run_turn
from app.agent.llm import LLM
from app.auth.deps import DbConn, WebUser, _bearer
from app.auth.tokens import AuthUser, resolve_token
from app.errors import AppError
from app.models import ChatIn, ChatMessage, ConversationDetail, ConversationSummary

router = APIRouter(tags=["chat"])


def chat_user(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]) -> AuthUser:
    """Web-token auth in its own short transaction, so a long chat stream holds no DB connection."""
    if creds is None or creds.scheme.lower() != "bearer" or not creds.credentials:
        raise AppError("UNAUTHORIZED", "Missing bearer token", status=401)
    with db.transaction() as conn:
        user = resolve_token(conn, creds.credentials.strip(), ("web",))
    if user is None:
        raise AppError("UNAUTHORIZED", "This needs a valid login token (from /api/auth/login)", status=401)
    return user


def chat_llm() -> LLM | None:
    """The LLM for a turn; None means the default (Gemini, then Groq). Tests override this."""
    return None


def sse(event: AgentEvent) -> str:
    """One Server-Sent Event."""
    return f"event: {event.type}\ndata: {json.dumps(event.data, ensure_ascii=False, default=str)}\n\n"


@router.post("/api/chat")
async def chat(
    body: ChatIn,
    user: Annotated[AuthUser, Depends(chat_user)],
    llm: Annotated[LLM | None, Depends(chat_llm)],
) -> StreamingResponse:
    """Run one Genie turn and stream its events (conversation, text_delta, tool_start, tool_end,
    cart, preview, order, done | error). A bad message or someone else's conversation fails as a
    normal JSON error before the stream starts."""
    events = run_turn(user.id, body.conversation_id, body.message, llm=llm)
    first = await anext(events)  # raises AppError (404 / 422) before anything is streamed

    async def stream() -> AsyncIterator[str]:
        """The first event, then the rest as they come."""
        yield sse(first)
        async for event in events:
            yield sse(event)

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/conversations")
def list_conversations(user: WebUser, conn: DbConn) -> list[ConversationSummary]:
    """The caller's conversations, most recent first."""
    return [ConversationSummary(**r) for r in store.list_conversations(conn, user.id)]


@router.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, user: WebUser, conn: DbConn) -> ConversationDetail:
    """One of the caller's conversations with its messages (404 for anyone else's)."""
    conv, rows = store.get_conversation(conn, user.id, conversation_id)
    messages: list[Any] = [ChatMessage(**r) for r in rows]
    return ConversationDetail(**conv, messages=messages)
