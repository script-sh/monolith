"""The daily generation allowance (`GENERATION_SPEC.md` D7).

Fails closed, unlike every other throttle here: the endpoint behind it costs money per call, and an
unreachable cache must not turn it into an unmetered one. Reading the count fails open, because a
page showing "0 used" is harmless and a page that will not render is not.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.core.errors.base import TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.errors.generation_errors import GenerationUnavailableError

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.domain.users.value_objects.user_id import UserId

logger = get_logger(__name__)

_KEY: Final = "generate:user"
WINDOW_SECONDS: Final = 86_400


class GenerationQuota:
    def __init__(self, limiter: RateLimiter, *, limit: int) -> None:
        self._limiter = limiter
        self.limit = limit

    async def consume(self, actor: UserId) -> int:
        """Records one generation and returns how many are left."""
        key = f"{_KEY}:{actor.value}"
        try:
            decision = await self._limiter.consume(
                key, limit=self.limit, window_seconds=WINDOW_SECONDS
            )
            if not decision.allowed:
                raise TooManyRequestsError(
                    "You have used all of today's generations.", decision.retry_after_seconds
                )
            used = await self._limiter.usage(key, window_seconds=WINDOW_SECONDS)
        except RateLimiterUnavailableError as down:
            logger.warning("Rate limiter unavailable; refusing generation")
            raise GenerationUnavailableError from down
        return max(0, self.limit - used)

    async def used(self, actor: UserId) -> int:
        try:
            return await self._limiter.usage(f"{_KEY}:{actor.value}", window_seconds=WINDOW_SECONDS)
        except RateLimiterUnavailableError:
            return 0
