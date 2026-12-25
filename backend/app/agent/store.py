"""Conversation storage for Genie (sync; the agent runs these in worker threads).

Every query is filtered by the owner's user_id. Message rows:
- user:      content {"text"}
- assistant: content {"text", "tool_calls": [{id, name, args, signature}]}; the turn's FINAL
             assistant row also carries tokens_in/out, cost_usd, latency_ms, llm_provider, llm_model
- tool:      content {"tool_call_id", "name", "args", "ok", "error_code", "blocked", "latency_ms",
             "summary", "result"} (result = what the model saw, possibly cut short)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg import Connection, Cursor
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from app.errors import AppError

TITLE_MAX = 60


@dataclass
class TurnUsage:
    """Usage stored on a turn's final assistant message."""

    tokens_in: int
    tokens_out: int
    cost_usd: float | None
    latency_ms: int
    llm_provider: str
    llm_model: str


def _uuid_or_404(value: str) -> UUID:
    """Parse a conversation id; anything malformed is simply not found."""
    try:
        return UUID(str(value).strip())
    except ValueError:
        raise AppError("NOT_FOUND", "Conversation not found", status=404) from None


def conversation_for_user(conn: Connection[DictRow], user_id: UUID, conversation_id: str) -> DictRow:
    """The caller's conversation (locked for this turn), or NOT_FOUND, also for someone else's."""
    row = conn.execute(
        "select id, title, agent_state, created_at, updated_at from conversations "
        "where id = %s and user_id = %s for update",
        (_uuid_or_404(conversation_id), user_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", "Conversation not found", status=404)
    return row


def create_conversation(conn: Connection[DictRow], user_id: UUID, first_message: str) -> DictRow:
    """A new conversation titled after the first message."""
    title = " ".join(first_message.split())[:TITLE_MAX]
    row = conn.execute(
        "insert into conversations (user_id, title) values (%s, %s) "
        "returning id, title, agent_state, created_at, updated_at",
        (user_id, title),
    ).fetchone()
    assert row is not None
    return row


def messages_cursor(conn: Connection[DictRow], conversation_id: UUID) -> Cursor[DictRow]:
    """The query for all messages of a conversation, oldest first, not yet fetched (so it can be
    sent in a pipeline with other statements). The caller has already checked ownership."""
    return conn.execute(
        "select id, role, content, turn, created_at, tokens_in, tokens_out, cost_usd, latency_ms, "
        "llm_provider, llm_model from messages where conversation_id = %s order by id",
        (conversation_id,),
    )


def load_messages(conn: Connection[DictRow], conversation_id: UUID) -> list[DictRow]:
    """All messages of a conversation, oldest first (caller has already checked ownership)."""
    return messages_cursor(conn, conversation_id).fetchall()


def add_message(conn: Connection[DictRow], conversation_id: UUID, role: str, content: dict[str, Any],
                turn: int, usage: TurnUsage | None = None) -> None:
    """Insert one message row."""
    conn.execute(
        "insert into messages (conversation_id, role, content, turn, tokens_in, tokens_out, cost_usd, latency_ms, "
        "llm_provider, llm_model) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (conversation_id, role, Jsonb(content), turn,
         usage.tokens_in if usage else None, usage.tokens_out if usage else None,
         usage.cost_usd if usage else None, usage.latency_ms if usage else None,
         usage.llm_provider if usage else None, usage.llm_model if usage else None),
    )


def save_state(conn: Connection[DictRow], conversation_id: UUID, state: dict[str, Any]) -> None:
    """Store the agent state and bump updated_at."""
    conn.execute(
        "update conversations set agent_state = %s, updated_at = now() where id = %s",
        (Jsonb(state), conversation_id),
    )


def list_conversations(conn: Connection[DictRow], user_id: UUID, limit: int = 50) -> list[DictRow]:
    """The caller's conversations, most recently active first."""
    return conn.execute(
        """
        select c.id, c.title, c.created_at, c.updated_at,
               (select count(*) from messages m where m.conversation_id = c.id and m.role = 'user') as turns
        from conversations c where c.user_id = %s
        order by c.updated_at desc, c.id desc limit %s
        """,
        (user_id, limit),
    ).fetchall()


def get_conversation(conn: Connection[DictRow], user_id: UUID, conversation_id: str) -> tuple[DictRow, list[DictRow]]:
    """One of the caller's conversations with its messages; NOT_FOUND for anyone else's."""
    row = conn.execute(
        "select id, title, created_at, updated_at from conversations where id = %s and user_id = %s",
        (_uuid_or_404(conversation_id), user_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", "Conversation not found", status=404)
    return row, load_messages(conn, row["id"])
