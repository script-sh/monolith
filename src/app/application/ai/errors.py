from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.core.errors.base import (
    PaymentRequiredError,
    ServiceUnavailableError,
    TooManyRequestsError,
    ValidationError,
)
from src.app.domain.ai.providers import ProviderFailure
from src.app.domain.playbooks.errors.generation_errors import GenerationUnavailableError

if TYPE_CHECKING:
    from src.app.application.common.ports.ai_models import ProviderError, Route

RATE_LIMIT_FALLBACK_SECONDS = 10


class InsufficientFundsError(PaymentRequiredError):
    code = "ai_insufficient_funds"

    def __init__(self) -> None:
        super().__init__("The model provider reports no funds left; top it up and test it again.")


class InvalidKeyError(ServiceUnavailableError):
    code = "ai_invalid_key"

    def __init__(self) -> None:
        super().__init__("The model provider does not accept this workspace's key.")


class AiProviderDisabledError(ServiceUnavailableError):
    code = "ai_provider_disabled"

    def __init__(self) -> None:
        super().__init__(
            "This purpose is assigned to a provider that is disabled; enable it or remove "
            "the assignment."
        )


class AiRateLimitedError(TooManyRequestsError):
    code = "ai_rate_limited"

    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("The model provider is rate limiting this workspace.", retry_after_seconds)


def refusal_for(failure: ProviderError, route: Route) -> Exception:
    if route.provider_id is None:
        return GenerationUnavailableError()
    if failure.reason is ProviderFailure.INSUFFICIENT_FUNDS:
        return InsufficientFundsError()
    if failure.reason is ProviderFailure.INVALID_KEY:
        return InvalidKeyError()
    if failure.reason is ProviderFailure.RATE_LIMITED:
        return AiRateLimitedError(failure.retry_after or RATE_LIMIT_FALLBACK_SECONDS)
    return GenerationUnavailableError()


class AllowanceSpentError(PaymentRequiredError):
    code = "ai_allowance_spent"

    def __init__(self) -> None:
        super().__init__("Today's free assistant allowance is spent; it renews at midnight UTC.")


class PersonLimitReachedError(PaymentRequiredError):
    code = "ai_person_limit_reached"

    def __init__(self) -> None:
        super().__init__(
            "You have used today's share of this workspace's AI spend; it renews at midnight UTC, "
            "or an admin can raise it."
        )


class AllowanceUnavailableError(ServiceUnavailableError):
    code = "ai_allowance_unavailable"

    def __init__(self) -> None:
        super().__init__("The free allowance cannot be checked right now; try again shortly.")


class AiProviderDownError(ServiceUnavailableError):
    code = "ai_provider_down"

    def __init__(self) -> None:
        super().__init__("The model provider did not answer.")


class AiUnassignedError(ServiceUnavailableError):
    code = "ai_unassigned"

    def __init__(self) -> None:
        super().__init__("This workspace has no model for the assistant.")


class ModelNotAllowedError(ValidationError):
    code = "ai_model_not_allowed"
    field = "model"

    def __init__(self) -> None:
        super().__init__("This model is not on the workspace's list of chat models.")


class EffortUnsupportedError(ValidationError):
    code = "ai_effort_unsupported"
    field = "effort"

    def __init__(self) -> None:
        super().__init__("This model does not take a reasoning effort.")


class ModelUnavailableError(ValidationError):
    code = "ai_model_unavailable"
    field = "model"

    def __init__(self, reason: str) -> None:
        super().__init__(
            "This chat model cannot be used now: "
            + {
                "missing": "the provider no longer lists it.",
                "no_tools": "it does not call tools.",
            }.get(reason, reason)
        )
        self.reason = reason
