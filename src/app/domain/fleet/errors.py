from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)


class MachineNotFoundError(NotFoundError):
    code = "machine_not_found"

    def __init__(self) -> None:
        super().__init__("No such machine.")


class MachineLimitError(ConflictError):
    code = "machine_limit"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A workspace holds at most {limit} enrolled machines; revoke one first.")


class InvalidLabelsError(ValidationError):
    code = "invalid_labels"
    field = "labels"


class InvalidMachineNameError(ValidationError):
    code = "invalid_machine_name"
    field = "name"


class InvalidFactsError(ValidationError):
    code = "invalid_facts"
    field = "facts"


class MachineCredentialError(UnauthorizedError):
    """E4: unknown, revoked, or enrolled with a token that no longer works - one answer."""

    code = "machine_credential_invalid"

    def __init__(self) -> None:
        super().__init__("This machine is not enrolled any more; enrol it again.")


class EnrolmentRefusedError(UnauthorizedError):
    code = "enrolment_refused"

    def __init__(self) -> None:
        super().__init__("Enrolment needs a live machine token of the workspace.")
