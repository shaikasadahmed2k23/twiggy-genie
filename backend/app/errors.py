"""The single error shape: {"error": {"code": "...", "message": "..."}}, plus handlers."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    """A domain error with a stable machine-readable code and an HTTP status.

    commit=True asks get_conn to keep the request's writes despite the error. Use it only when a
    write made before the error is deliberate (an allergen declared on a rejected add_to_cart);
    by default every error rolls the request back.
    """

    def __init__(self, code: str, message: str, status: int = 400, *, commit: bool = False,
                 headers: dict[str, str] | None = None) -> None:
        """Store code, human message, HTTP status, whether to commit anyway, and extra response headers."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.commit = commit
        self.headers = headers or {}


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    """Build the one error shape used by REST and (later) MCP tools."""
    return {"error": {"code": code, "message": message}}


def install_error_handlers(app: FastAPI) -> None:
    """Make every error response, including FastAPI's own, use the one shape."""

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        """Render AppError."""
        headers = {**({"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}), **exc.headers}
        return JSONResponse(error_body(exc.code, exc.message), status_code=exc.status, headers=headers or None)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        """Render request-body/query validation failures."""
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", []) if p != "body")
        msg = f"{where}: {first.get('msg', 'invalid input')}" if where else first.get("msg", "invalid input")
        return JSONResponse(error_body("VALIDATION_ERROR", msg), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Render 404/405 etc. from routing."""
        code = "NOT_FOUND" if exc.status_code == 404 else f"HTTP_{exc.status_code}"
        return JSONResponse(error_body(code, str(exc.detail)), status_code=exc.status_code)
