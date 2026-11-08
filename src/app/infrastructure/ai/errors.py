from __future__ import annotations

import logging
from enum import StrEnum
from typing import Final

import anthropic
import httpx
import openai

from src.app.application.common.ports.ai_models import ProviderError
from src.app.core.errors.base import AppError
from src.app.domain.ai.providers import ProviderFailure

logger = logging.getLogger(__name__)

RETRY_AFTER_DEFAULT: Final = 10
RETRY_AFTER_CEILING: Final = 60
_NOT_SENT: Final = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class Failure(StrEnum):
    INSUFFICIENT_FUNDS = "insufficient_funds"
    INVALID_KEY = "invalid_key"
    RATE_LIMITED = "rate_limited"
    PROVIDER_DOWN = "provider_down"
    MODEL_REJECTED = "model_rejected"


_STATUS_ERRORS: Final = (openai.APIStatusError, anthropic.APIStatusError)


def _body_says(error: Exception, *needles: str) -> bool:
    body = getattr(error, "body", None)
    text = str(body if body is not None else "").lower()
    return any(needle in text for needle in needles)


def _retry_after(error: Exception) -> int:
    response = getattr(error, "response", None)
    raw = None if response is None else response.headers.get("retry-after")
    try:
        seconds = int(float(raw)) if raw is not None else RETRY_AFTER_DEFAULT
    except ValueError:
        seconds = RETRY_AFTER_DEFAULT
    return max(1, min(RETRY_AFTER_CEILING, seconds))


def classify(error: Exception) -> tuple[Failure, int | None]:
    if isinstance(error, _STATUS_ERRORS):
        status = error.status_code
        if status in (401, 403):
            return Failure.INVALID_KEY, None
        if status == 402:
            return Failure.INSUFFICIENT_FUNDS, None
        if status == 429:
            if _body_says(error, "insufficient_quota"):
                return Failure.INSUFFICIENT_FUNDS, None
            return Failure.RATE_LIMITED, _retry_after(error)
        if status == 400 and _body_says(error, "credit balance is too low"):
            return Failure.INSUFFICIENT_FUNDS, None
        if status in (400, 404, 422):
            return Failure.MODEL_REJECTED, None
        return Failure.PROVIDER_DOWN, None
    return Failure.PROVIDER_DOWN, None


def mentions_temperature(error: Exception) -> bool:
    return (
        isinstance(error, _STATUS_ERRORS)
        and error.status_code == 400
        and _body_says(error, "temperature")
    )


def rejects_the_request(error: Exception) -> bool:
    return (
        isinstance(error, _STATUS_ERRORS)
        and error.status_code == 400
        and classify(error)[0] is Failure.MODEL_REJECTED
    )


def never_sent(error: BaseException) -> bool:
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, _NOT_SENT):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


_CALL_FAILURE: Final = {
    Failure.INSUFFICIENT_FUNDS: ProviderFailure.INSUFFICIENT_FUNDS,
    Failure.INVALID_KEY: ProviderFailure.INVALID_KEY,
    Failure.RATE_LIMITED: ProviderFailure.RATE_LIMITED,
    Failure.PROVIDER_DOWN: ProviderFailure.PROVIDER_DOWN,
    Failure.MODEL_REJECTED: ProviderFailure.PROVIDER_DOWN,
}


def answered_with_status(error: BaseException) -> bool:
    return isinstance(error, _STATUS_ERRORS)


def reason_of(error: Exception) -> ProviderFailure:
    return _CALL_FAILURE[classify(error)[0]]


def model_rejected(error: Exception) -> bool:
    return classify(error)[0] is Failure.MODEL_REJECTED


def provider_error(error: Exception, kind: str) -> Exception:
    if isinstance(error, AppError | ProviderError):
        return error
    failure, retry_after = classify(error)
    status = getattr(error, "status_code", None)
    logger.warning(
        "ai_provider_call_failed",
        extra={"provider_kind": kind, "status_code": status, "reason": failure.value},
    )
    return ProviderError(_CALL_FAILURE[failure], retry_after)
