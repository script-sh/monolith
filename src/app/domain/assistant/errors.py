from __future__ import annotations

from typing import ClassVar

from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
    ValidationError,
)


class ChatNotFoundError(NotFoundError):
    code = "chat_not_found"

    def __init__(self) -> None:
        super().__init__("No such chat.")


class SessionEndedError(ConflictError):
    code = "session_ended"

    def __init__(self) -> None:
        super().__init__("This chat has ended; start a new one.")


class AssistantDisabledError(ConflictError):
    code = "assistant_disabled"

    def __init__(self) -> None:
        super().__init__("The assistant is switched off in this workspace.")


class AssistantUnavailableError(ServiceUnavailableError):
    code = "assistant_unavailable"

    def __init__(self) -> None:
        super().__init__("The assistant is not set up on this server.")


class AssistantRateLimitedError(TooManyRequestsError):
    code = "assistant_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("Too many messages; wait before sending another.", retry_after_seconds)


class InvalidMessageError(ValidationError):
    code = "invalid_message"
    field: ClassVar[str | None] = "text"

    def __init__(self) -> None:
        super().__init__("A message needs some text.")


class InvalidContextError(ValidationError):
    code = "invalid_context"
    field: ClassVar[str | None] = "context"

    def __init__(self, reason: str) -> None:
        super().__init__(f"The page context is not a destination of the assistant: {reason}.")


class InvalidTitleError(ValidationError):
    code = "invalid_title"
    field: ClassVar[str | None] = "title"

    def __init__(self) -> None:
        super().__init__("A title needs 1 to 200 characters.")
