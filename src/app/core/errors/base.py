from __future__ import annotations


class AppError(Exception):
    code = "internal_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(AppError):
    code = "not_found"


class ConflictError(AppError):
    code = "conflict"


class ValidationError(AppError):
    code = "validation_error"


class UnauthorizedError(AppError):
    code = "unauthorized"


class ForbiddenError(AppError):
    code = "forbidden"
