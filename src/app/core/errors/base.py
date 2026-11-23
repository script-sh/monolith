from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar


@dataclass(frozen=True, slots=True)
class FieldError:
    field: str
    code: str
    message: str


class AppError(Exception):
    code = "internal_error"
    # Set by subclasses that blame one input, so a form can highlight it without the
    # client keeping its own code-to-field table.
    field: ClassVar[str | None] = None

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    @property
    def fields(self) -> list[FieldError]:
        if self.field is None:
            return []
        return [FieldError(field=self.field, code=self.code, message=self.message)]

    @property
    def details(self) -> dict[str, Any] | None:
        return None


class NotFoundError(AppError):
    code = "not_found"


class ConflictError(AppError):
    code = "conflict"


class ConflictingFieldsError(ConflictError):
    """Several conflicts at once, so a form is not corrected one round trip at a time."""

    code = "conflict"

    def __init__(self, conflicts: list[AppError]) -> None:
        super().__init__("Some fields are already taken.")
        self._conflicts = conflicts

    @property
    def fields(self) -> list[FieldError]:
        return [field for conflict in self._conflicts for field in conflict.fields]


class ValidationError(AppError):
    code = "validation_error"


class PaymentRequiredError(AppError):
    code = "payment_required"


class UnauthorizedError(AppError):
    code = "unauthorized"


class ForbiddenError(AppError):
    code = "forbidden"


class TooManyRequestsError(AppError):
    code = "too_many_requests"

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class ServiceUnavailableError(AppError):
    code = "service_unavailable"


class RequestTimeoutError(AppError):
    code = "request_timeout"


class PayloadTooLargeError(AppError):
    code = "payload_too_large"


class UnsupportedMediaTypeError(AppError):
    code = "unsupported_media_type"
