from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING, Any

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.app.core.errors.base import (
    AppError,
    ConflictError,
    FieldError,
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
    PaymentRequiredError,
    RequestTimeoutError,
    ServiceUnavailableError,
    TooManyRequestsError,
    UnauthorizedError,
    UnsupportedMediaTypeError,
    ValidationError,
)
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

logger = get_logger(__name__)

_STATUS_BY_ERROR: list[tuple[type[AppError], int]] = [
    (NotFoundError, 404),
    (ConflictError, 409),
    (ValidationError, 422),
    (PaymentRequiredError, 402),
    (UnauthorizedError, 401),
    (ForbiddenError, 403),
    (RequestTimeoutError, 408),
    (PayloadTooLargeError, 413),
    (UnsupportedMediaTypeError, 415),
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
    retry_after = getattr(error, "retry_after_seconds", None)
    if (
        isinstance(error, TooManyRequestsError | ServiceUnavailableError)
        and retry_after is not None
    ):
        return {"Retry-After": str(retry_after)}
    return None


def _envelope(
    code: str,
    message: str,
    fields: list[FieldError] | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every response the API can fail with has this one shape, so a client parses once."""
    body: dict[str, Any] = {"code": code, "message": message}
    if fields:
        body["fields"] = [{"field": f.field, "code": f.code, "message": f.message} for f in fields]
    if details:
        body["details"] = details
    return {"error": body}


def app_error_response(exc: AppError) -> JSONResponse:
    """For a route that must put a header on its own failure, which an exception cannot."""
    status_code = _status_for(exc)
    return JSONResponse(
        status_code=status_code,
        content=_envelope(exc.code, exc.message, exc.fields, exc.details),
        headers=_headers_for(exc, status_code),
    )


async def _handle_app_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):
        return await _handle_unexpected(request, exc)
    return app_error_response(exc)


async def _handle_request_validation(request: Request, exc: Exception) -> JSONResponse:
    """Schema failures reach the client in the same envelope as domain ones."""
    errors = exc.errors() if isinstance(exc, RequestValidationError) else []
    return JSONResponse(
        status_code=422,
        content=_envelope(
            "validation_error",
            "Some fields are invalid.",
            [
                FieldError(
                    # The first element is the location - body, query - not a field name.
                    field=".".join(str(part) for part in error["loc"][1:]),
                    code=str(error["type"]),
                    message=str(error["msg"]),
                )
                for error in errors
            ],
        ),
    )


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    status_code = exc.status_code if isinstance(exc, StarletteHTTPException) else 500
    phrase = HTTPStatus(status_code).phrase
    detail = getattr(exc, "detail", None)
    return JSONResponse(
        status_code=status_code,
        content=_envelope(
            HTTPStatus(status_code).name.lower(),
            str(detail) if detail else phrase,
        ),
        headers={"WWW-Authenticate": "Bearer"} if status_code == 401 else None,
    )


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Logged in full, reported as nothing: an internal message is not a user-facing one."""
    logger.exception("Unhandled error while serving %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content=_envelope("internal_error", "Something went wrong."),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(RequestValidationError, _handle_request_validation)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected)
