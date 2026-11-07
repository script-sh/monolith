from __future__ import annotations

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
