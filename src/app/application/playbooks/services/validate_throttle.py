"""Rate limiting for dry runs. Every call runs shellcheck, and the expected caller is a generator
retrying in a loop - so it is bounded per account. It fails open like `PullThrottle`: our cache
being down should not stop somebody checking a playbook."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.errors.base import TooManyRequestsError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

_KEY: Final = "validate:user"


class ValidateThrottle:
    def __init__(self, limiter: RateLimiter, *, limit: int, window_seconds: int) -> None:
        self._limiter = limiter
        self._limit = limit
        self._window_seconds = window_seconds

    async def check(self, actor: UserId) -> None:
        try:
            decision = await self._limiter.consume(
                f"{_KEY}:{actor.value}", limit=self._limit, window_seconds=self._window_seconds
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing validation unthrottled")
            return
        if not decision.allowed:
            raise TooManyRequestsError(
                "Too many checks; wait before trying again.", decision.retry_after_seconds
            )
