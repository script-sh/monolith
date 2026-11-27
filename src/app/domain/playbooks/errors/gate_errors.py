"""What a blocked publish says.

One error carries every finding, because a user fixing six steps one round trip at a time is the
complaint `BACKEND_ISSUES.md` P-3 makes about an error that cannot name the step it blames.
"""

from __future__ import annotations

from src.app.core.errors.base import FieldError, ServiceUnavailableError, ValidationError


class GateFailedError(ValidationError):
    """Subclasses `ValidationError` rather than reusing `ConflictingFieldsError`, whose shape this
    borrows: that one is a `ConflictError`, and the status handler returns the first `isinstance`
    match, so inheriting from it would answer 409 for what is plainly a 422.
    """

    code = "gate_failed"

    def __init__(self, findings: list[FieldError]) -> None:
        super().__init__("This version did not pass the safety checks.")
        self._findings = findings

    @property
    def fields(self) -> list[FieldError]:
        return list(self._findings)


class GateBusyError(ServiceUnavailableError):
    """Each API process runs a few checks at once; one that waited too long for its turn refuses
    rather than piling up processes and scratch files (AV-6)."""

    code = "gate_busy"

    def __init__(self) -> None:
        super().__init__("The safety checks are busy. Nothing was published; try again shortly.")


class GateUnavailableError(ServiceUnavailableError):
    """A gate that can be bypassed by killing a subprocess is not a gate, so a checker that is
    missing, crashed or hung refuses the publish instead of waving it through.
    """

    code = "gate_unavailable"

    def __init__(self) -> None:
        super().__init__("The safety checks could not be run. Nothing was published.")


class PolicyViolationError(ValidationError):
    """The workspace's denylist refuses these steps (`POLICIES_SPEC.md` P3, P10). The gate's
    field shape, so the editor lands each one on its step."""

    code = "policy_violation"

    def __init__(self, findings: list[FieldError]) -> None:
        super().__init__("This organisation's policy does not allow these steps.")
        self._findings = findings

    @property
    def fields(self) -> list[FieldError]:
        return list(self._findings)
