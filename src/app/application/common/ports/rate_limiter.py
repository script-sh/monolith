from abc import ABC, abstractmethod
from dataclasses import dataclass


class RateLimiterUnavailableError(Exception):
    """Raised by adapters instead of a driver error, so each use case can decide whether
    losing the limiter means failing closed or carrying on."""


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    retry_after_seconds: int


class RateLimiter(ABC):
    @abstractmethod
    async def consume(self, key: str, *, limit: int, window_seconds: int) -> RateLimitDecision:
        """Records one hit and reports whether it was within the limit. Checking and
        recording are one atomic step, or two concurrent callers both read a count below
        the limit and both proceed."""

    @abstractmethod
    async def usage(self, key: str, *, window_seconds: int) -> int:
        """How many hits the window currently holds, without recording one."""
