"""POST /api/mcp/token, GET /api/mcp/tokens, DELETE /api/mcp/tokens/{id}: a logged-in user's MCP tokens."""
from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.auth.deps import DbConn, WebUser
from app.models import McpTokenInfo, McpTokenIssued
from app.services import mcp_tokens

router = APIRouter(prefix="/api/mcp", tags=["mcp tokens"])


@router.post("/token", status_code=status.HTTP_201_CREATED)
def issue(user: WebUser, conn: DbConn) -> McpTokenIssued:
    """Issue an MCP token (30 days). The token is shown only in this response."""
    return mcp_tokens.issue_mcp_token(conn, user.id)


@router.get("/tokens")
def list_tokens(user: WebUser, conn: DbConn) -> list[McpTokenInfo]:
    """The caller's MCP tokens, without the tokens themselves."""
    return mcp_tokens.list_mcp_tokens(conn, user.id)


@router.delete("/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke(token_id: str, user: WebUser, conn: DbConn) -> Response:
    """Revoke one of the caller's MCP tokens; it stops working on /mcp immediately."""
    mcp_tokens.revoke_mcp_token(conn, user.id, token_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
