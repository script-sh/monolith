from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    TooManyRequestsError,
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


class LiveLimitReachedError(TooManyRequestsError):
    code = "live_limit_reached"

    def __init__(self, scope: str) -> None:
        super().__init__(f"Too many machines are live {scope}; try again in a minute.", 60)


class LiveUnavailableError(ServiceUnavailableError):
    code = "live_unavailable"

    def __init__(self) -> None:
        super().__init__("Live metrics are unavailable right now.")


class LiveSampleTooLargeError(ValidationError):
    code = "live_sample_too_large"

    def __init__(self) -> None:
        super().__init__("A live sample is at most 4 KiB.")


class TooManyLiveStreamsError(TooManyRequestsError):
    code = "too_many_streams"

    def __init__(self, limit: int) -> None:
        super().__init__(f"At most {limit} live streams may be open at once; close one first.", 30)


class InvalidLiveSampleError(ValidationError):
    code = "invalid_live_sample"

    def __init__(self) -> None:
        super().__init__("The live sample does not match the metrics schema.")
