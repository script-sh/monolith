"""Rate limiting for publishing (create, mint, fork, restore). Each one compiles the script and runs
the whole gate, bashlex and shellcheck included, and it holds a thread and a subprocess for as long
as that takes - so it is bounded per account, like `ValidateThrottle`, and fails open the same way:
our cache being down should not stop somebody saving their work."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.errors.base import TooManyRequestsError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

_KEY: Final = "publish:user"


class PublishThrottle:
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
            logger.warning("Rate limiter unavailable; allowing publish unthrottled")
            return
        if not decision.allowed:
            raise TooManyRequestsError(
                "Too many versions published; wait before trying again.",
                decision.retry_after_seconds,
            )
