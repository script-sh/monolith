from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.logging.logger import get_logger
from src.app.domain.assistant.errors import AssistantRateLimitedError, DictationRateLimitedError

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter

logger = get_logger(__name__)

_KEY: Final = "assistant:messages:user"
_WINDOW_SECONDS: Final = 60


class AssistantThrottle:
    def __init__(self, limiter: RateLimiter, *, limit: int) -> None:
        self._limiter = limiter
        self._limit = limit

    async def check(self, user_id: int) -> None:
        try:
            decision = await self._limiter.consume(
                f"{_KEY}:{user_id}", limit=self._limit, window_seconds=_WINDOW_SECONDS
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing the message unthrottled")
            return
        if not decision.allowed:
            raise AssistantRateLimitedError(decision.retry_after_seconds)


class DictationThrottle:
    def __init__(self, limiter: RateLimiter, *, limit: int) -> None:
        self._limiter = limiter
        self._limit = limit

    async def check(self, user_id: int) -> None:
        try:
            decision = await self._limiter.consume(
                f"assistant:dictation:user:{user_id}",
                limit=self._limit,
                window_seconds=_WINDOW_SECONDS,
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing the dictation unthrottled")
            return
        if not decision.allowed:
            raise DictationRateLimitedError(max(decision.retry_after_seconds, 1))
