"""Enrolment throttle (T6): per address before the token is looked up, so guessing tokens is
slow, and per token after, so one leaked token cannot mint a fleet of credentials in a burst.

It fails **closed**, unlike the pull and the heartbeat: an enrolment is a person setting a server
up, and every one of them mints a credential that pulls scripts. A limiter outage delays that
setup by a minute; failing open would make the limit vanish exactly when it cannot be watched."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.throttle_key import throttle_address
from src.app.core.errors.base import TooManyRequestsError

if TYPE_CHECKING:
    from src.app.application.common.ports.rate_limiter import RateLimiter

ENROLMENTS_PER_ADDRESS: Final = 10
ENROLMENTS_PER_TOKEN: Final = 60
ENROL_WINDOW_SECONDS: Final = 600
LIMITER_DOWN_RETRY_SECONDS: Final = 60


class EnrolThrottle:
    def __init__(
        self,
        limiter: RateLimiter,
        *,
        per_address: int = ENROLMENTS_PER_ADDRESS,
        per_token: int = ENROLMENTS_PER_TOKEN,
        window_seconds: int = ENROL_WINDOW_SECONDS,
    ) -> None:
        self._limiter = limiter
        self._per_address = per_address
        self._per_token = per_token
        self._window_seconds = window_seconds

    async def check_address(self, client_ip: str | None) -> None:
        """An address that cannot be resolved shares one bucket rather than skipping the limit."""
        address = "unresolved" if client_ip is None else throttle_address(client_ip)
        await self._consume(f"enrol:ip:{address}", self._per_address)

    async def check_token(self, token_id: int) -> None:
        await self._consume(f"enrol:token:{token_id}", self._per_token)

    async def _consume(self, key: str, limit: int) -> None:
        try:
            decision = await self._limiter.consume(
                key, limit=limit, window_seconds=self._window_seconds
            )
        except RateLimiterUnavailableError as down:
            raise TooManyRequestsError(
                "Enrolment is paused for a moment; try again shortly.", LIMITER_DOWN_RETRY_SECONDS
            ) from down
        if not decision.allowed:
            raise TooManyRequestsError(
                "Too many enrolments; wait before enrolling another server.",
                decision.retry_after_seconds,
            )
