from __future__ import annotations

from typing import Any

from src.app.core.errors.base import ConflictError, NotFoundError


class ChangeRequestNotFoundError(NotFoundError):
    code = "change_request_not_found"

    def __init__(self) -> None:
        super().__init__("No such change request.")


class ChangeRequestStaleError(ConflictError):
    code = "change_request_stale"

    def __init__(self) -> None:
        super().__init__(
            "The playbook changed since this request was opened; reject it and let the agent "
            "propose again against the current version."
        )


class ChangeRequestDecidedError(ConflictError):
    code = "change_request_decided"

    def __init__(self) -> None:
        super().__init__("This change request was already decided.")


class ConfirmationRequiredError(ConflictError):
    code = "confirmation_required"

    def __init__(self, expected: str) -> None:
        super().__init__(
            f"This request from the assistant is high-impact; type {expected!r} as `confirm` "
            "to approve it."
        )
        self.expected = expected

    @property
    def details(self) -> dict[str, Any]:
        return {"expected": self.expected}
