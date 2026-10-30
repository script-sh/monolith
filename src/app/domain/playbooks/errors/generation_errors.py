"""What a generation request can fail with (`GENERATION_SPEC.md` API table)."""

from __future__ import annotations

from src.app.core.errors.base import ConflictError, ServiceUnavailableError, ValidationError


class GenerationDisabledError(ServiceUnavailableError):
    code = "generation_disabled"

    def __init__(self) -> None:
        super().__init__("Generation is not configured on this server.")


class GenerationUnavailableError(ServiceUnavailableError):
    code = "generation_unavailable"

    def __init__(self) -> None:
        super().__init__("Generation is unavailable right now; try again shortly.")


class GenerationRefusedError(ValidationError):
    """The model's own sentence is the message: it is the only explanation there is."""

    code = "generation_refused"
    field = "description"


class GenerationFailedError(ValidationError):
    code = "generation_failed"
    field = "description"

    def __init__(self) -> None:
        super().__init__(
            "No usable steps could be produced from this description. Try describing the "
            "result in more concrete terms."
        )


class ExplanationRefusedError(ValidationError):
    code = "explanation_refused"


class AnalysisNotRetryableError(ConflictError):
    code = "analysis_not_retryable"

    def __init__(self) -> None:
        super().__init__("Only a failed or skipped analysis can be run again.")
