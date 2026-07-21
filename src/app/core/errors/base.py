"""Base error hierarchy shared by the domain and application layers.

These are transport-agnostic: the presentation layer is responsible for
mapping each subclass onto an HTTP status code and response body.
"""

from __future__ import annotations


class AppError(Exception):
    """Base class for every expected (non-bug) application error."""

    code = "internal_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(AppError):
    """A requested resource does not exist."""

    code = "not_found"


class ConflictError(AppError):
    """The request conflicts with the current state (e.g. duplicate)."""

    code = "conflict"


class ValidationError(AppError):
    """The input failed a business or invariant validation rule."""

    code = "validation_error"


class UnauthorizedError(AppError):
    """Authentication is missing or invalid."""

    code = "unauthorized"


class ForbiddenError(AppError):
    """The caller is authenticated but not allowed to perform the action."""

    code = "forbidden"
