"""POST /api/chat (SSE stream of a Genie turn), GET /api/conversations, GET /api/conversations/{id}.

All three need a web login token. Thin: the turn itself is app.agent.genie.run_turn.

The turn runs in its own task, detached from the HTTP response: if the browser disconnects mid-
stream, only the forwarding stops. The turn still finishes and stores its reply and tool rows.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.agent import store
from app.agent.genie import AgentEvent, run_turn
from app.agent.llm import LLM
from app.api.sse import SSE_HEADERS, sse
from app.auth.deps import DbConn, StreamWebUser, WebUser
from app.models import ChatIn, ChatMessage, ConversationDetail, ConversationSummary

log = logging.getLogger(__name__)
router = APIRouter(tags=["chat"])

# Turns still running (a reference keeps a task alive until it finishes, even with no listener).
running_turns: set[asyncio.Task[None]] = set()


def chat_llm() -> LLM | None:
    """The LLM for a turn; None means the default (Gemini, then Groq). Tests override this."""
    return None


def detach(first: AgentEvent, events: AsyncIterator[AgentEvent]) -> tuple[AsyncIterator[str], asyncio.Task[None]]:
    """Run the rest of a turn in its own task; return the SSE text stream that forwards its events
    and the task. Closing the stream (a disconnect) does not stop the task."""
    queue: asyncio.Queue[AgentEvent | None] = asyncio.Queue()

    async def produce() -> None:
        """Drive the turn to the end, whoever is listening."""
        try:
            async for event in events:
                queue.put_nowait(event)
        except Exception:  # run_turn handles its own failures; this is a last resort (e.g. storing failed)
            log.exception("detached chat turn failed")
            queue.put_nowait(AgentEvent("error", {
                "code": "INTERNAL_ERROR", "message": "Something went wrong. Please try again.",
            }))
        finally:
            queue.put_nowait(None)

    task = asyncio.create_task(produce())
    running_turns.add(task)
    task.add_done_callback(running_turns.discard)

    async def forward() -> AsyncIterator[str]:
        """The first event, then the rest as they come."""
        yield sse(first.type, first.data)
        while (event := await queue.get()) is not None:
            yield sse(event.type, event.data)

    return forward(), task


@router.post("/api/chat")
async def chat(
    body: ChatIn,
    user: StreamWebUser,
    llm: Annotated[LLM | None, Depends(chat_llm)],
) -> StreamingResponse:
    """Run one Genie turn and stream its events (conversation, text_delta, tool_start, tool_end,
    cart, preview, order, done | error). A bad message or someone else's conversation fails as a
    normal JSON error before the stream starts."""
    events = run_turn(user.id, body.conversation_id, body.message, llm=llm)
    first = await anext(events)  # raises AppError (404 / 422) before anything is streamed
    stream, _ = detach(first, events)
    return StreamingResponse(stream, media_type="text/event-stream", headers=SSE_HEADERS)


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
