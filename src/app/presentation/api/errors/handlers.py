from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse

from src.app.core.errors.base import (
    AppError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
)

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

_STATUS_BY_ERROR: list[tuple[type[AppError], int]] = [
    (NotFoundError, 404),
    (ConflictError, 409),
    (ValidationError, 422),
    (UnauthorizedError, 401),
    (ForbiddenError, 403),
    (TooManyRequestsError, 429),
    (ServiceUnavailableError, 503),
]


def _status_for(error: AppError) -> int:
    for error_type, status_code in _STATUS_BY_ERROR:
        if isinstance(error, error_type):
            return status_code
    return 500


def _headers_for(error: AppError, status_code: int) -> dict[str, str] | None:
    # RFC 9110 requires this on a 401, and it is what tells a client to authenticate.
    if status_code == 401:
        return {"WWW-Authenticate": "Bearer"}
    if isinstance(error, TooManyRequestsError):
        return {"Retry-After": str(error.retry_after_seconds)}
    return None


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    error = exc if isinstance(exc, AppError) else AppError(str(exc))
    status_code = _status_for(error)
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": error.code, "message": error.message}},
        headers=_headers_for(error, status_code),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
