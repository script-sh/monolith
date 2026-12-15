from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.core.errors.base import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)

if TYPE_CHECKING:
    import uuid


class JobNotFoundError(NotFoundError):
    code = "job_not_found"

    def __init__(self) -> None:
        super().__init__("No such job.")


class JobLogNotFoundError(NotFoundError):
    code = "job_log_not_found"

    def __init__(self) -> None:
        super().__init__("This job has no log.")


class JobNotQueuedError(ConflictError):
    code = "job_not_queued"

    def __init__(self) -> None:
        super().__init__("Only a job that has not started can be cancelled.")


class LeaseLostError(ConflictError):
    code = "lease_lost"

    def __init__(self) -> None:
        super().__init__("This job is no longer yours to report: stop reporting it.")


class VersionRejectedError(ConflictError):
    code = "version_rejected"

    def __init__(self) -> None:
        super().__init__("That version was rejected; it will never run.")


class AwaitingApprovalError(ConflictError):
    code = "awaiting_approval"

    def __init__(self) -> None:
        super().__init__("That version is waiting for approval; it can run once approved.")


class CheckUnsupportedError(ConflictError):
    code = "check_unsupported"

    def __init__(self) -> None:
        super().__init__(
            "That version was compiled before drift checks existed and would apply instead; "
            "publish it again to check with it."
        )


class InvalidTargetError(ValidationError):
    code = "invalid_target"
    field = "machine_ids"

    def __init__(self) -> None:
        super().__init__("Give either machine_ids or a selector, not both and not neither.")


class UnknownMachinesError(ValidationError):
    code = "unknown_machines"
    field = "machine_ids"

    def __init__(self, machine_ids: list[uuid.UUID]) -> None:
        super().__init__(
            "Not machines of this workspace: " + ", ".join(str(item) for item in machine_ids)
        )


class NoMachinesError(ValidationError):
    code = "no_machines"
    field = "machine_ids"

    def __init__(self, skipped: list[tuple[str, str]]) -> None:
        reasons = "; ".join(f"{name}: {reason}" for name, reason in skipped)
        super().__init__(
            "Nothing to run on." + (f" Skipped - {reasons}." if reasons else " No machine matches.")
        )


class LogTooLargeError(ValidationError):
    code = "log_too_large"
    field = "log"

    def __init__(self, limit: int) -> None:
        super().__init__(f"A log is at most {limit} bytes; send its tail.")


class InvalidFinishError(ValidationError):
    code = "invalid_finish"
    field = "exit_code"

    def __init__(self) -> None:
        super().__init__("Send exactly one of exit_code and error.")


class ResultTooLargeError(ValidationError):
    code = "result_too_large"
    field = "result"

    def __init__(self, limit: int) -> None:
        super().__init__(f"An inspection result is at most {limit} bytes.")


class InvalidResultError(ValidationError):
    code = "invalid_result"
    field = "result"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class InvalidJobParamsError(ValidationError):
    code = "invalid_params"
    field = "params"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)


class AgentTooOldError(ConflictError):
    code = "agent_too_old"

    def __init__(self, kind: str) -> None:
        super().__init__(
            f"This machine's agent cannot run a {kind} yet; update the agent on it first."
        )


class ConcurrentDispatchError(ConflictError):
    code = "concurrent_dispatch"

    def __init__(self) -> None:
        super().__init__("Another dispatch to these machines landed at the same moment; try again.")


class SigningOffError(ServiceUnavailableError):
    code = "signing_off"

    def __init__(self) -> None:
        super().__init__(
            "Signing is off on this platform, and a machine runs only a signed job; "
            "an administrator has to set SIGNING_KEY first."
        )
