"""Rate limiting for the one endpoint with no account behind it.

Modelled on `AuthThrottle.check_refresh`, including the part that matters most here: it fails
**open**. Somebody's deployment runs through this URL, and our cache being unavailable is not
their outage - a 503 from here would break a `curl … | bash` that had nothing to do with us.

It also skips rather than refuses when the client address cannot be established.
`resolve_client_ip` tells callers to fail closed, and that is right for a login; here a
misconfigured `TRUSTED_PROXY_HOPS` would return None for *every* request and take the whole
endpoint down to protect a rate limit.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.throttle_key import throttle_address
from src.app.core.errors.base import TooManyRequestsError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter

logger = get_logger(__name__)

_KEY: Final = "pull:ip"


class PullThrottle:
    _key: str = _KEY
    _message: str = "Too many requests for this script."

    def __init__(self, limiter: RateLimiter, *, limit: int, window_seconds: int) -> None:
        self._limiter = limiter
        self._limit = limit
        self._window_seconds = window_seconds

    async def check(self, *, client_ip: str | None) -> None:
        if client_ip is None:
            logger.warning("Client address unresolved; allowing pull unthrottled")
            return

        try:
            decision = await self._limiter.consume(
                f"{self._key}:{throttle_address(client_ip)}",
                limit=self._limit,
                window_seconds=self._window_seconds,
            )
        except RateLimiterUnavailableError:
            logger.warning("Rate limiter unavailable; allowing pull unthrottled")
            return

        if not decision.allowed:
            raise TooManyRequestsError(self._message, decision.retry_after_seconds)


class CatalogThrottle(PullThrottle):
    """`CATALOG_SPEC.md` L8: anonymous and read-only, so it fails open for the same reasons."""

    _key = "catalog:ip"
    _message = "Too many requests. Try again shortly."


class HeartbeatThrottle(PullThrottle):
    """`FLEET_SPEC.md` E8: one check-in per machine per window, keyed by the machine rather than
    an address, and failing open like the pull so a cache outage does not mark a fleet dead."""

    _key = "heartbeat:machine"
    _message = "Checked in too recently; wait before the next heartbeat."


class InventoryThrottle(PullThrottle):
    """`MACHINE_INSIGHT_PLAN` 2.2: one inventory per machine per window, keyed by the machine."""

    _key = "inventory:machine"
    _message = "An inventory was sent a moment ago; wait before the next one."
