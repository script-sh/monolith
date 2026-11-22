from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.throttle_key import throttle_address
from src.app.core.errors.base import ServiceUnavailableError, TooManyRequestsError
from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.cache import Cache
    from src.app.application.common.ports.rate_limiter import RateLimiter
    from src.app.core.config.settings import ThrottleSettings
    from src.app.domain.users.value_objects.email import Email

logger = get_logger(__name__)

_LOGIN_IP: Final = "rl:login:ip:{}"
_REGISTER_IP: Final = "rl:register:ip:{}"
_REFRESH_IP: Final = "rl:refresh:ip:{}"
_EMAIL_IP: Final = "rl:email:ip:{}"
_PROBE_IP: Final = "rl:probe:ip:{}"
_OAUTH_IP: Final = "rl:oauth:ip:{}"
_LOGIN_FAILURES: Final = "authn:login:fail:{}"
_LOGIN_BLOCK: Final = "authn:login:block:{}"

_THROTTLED_MESSAGE: Final = "Too many attempts. Try again later."
_UNAVAILABLE_MESSAGE: Final = "Authentication is temporarily unavailable."

_DEPENDENCY_OUTAGES = (CacheUnavailableError, RateLimiterUnavailableError)


def _account_digest(email: Email) -> str:
    """Hashed so no address reaches the Redis keyspace or a MONITOR stream. The value
    object has already stripped and lowercased, so case variants share one bucket."""
    return hashlib.sha256(str(email).encode()).hexdigest()


class AuthThrottle:
    """Owns the per-endpoint failure policy as well as the limits: a login or a
    registration refuses to proceed without a working limiter, while a refresh carries on,
    since possession of a rotating token with replay detection already guards it."""

    def __init__(
        self,
        limiter: RateLimiter,
        cache: Cache,
        settings: ThrottleSettings,
        *,
        require_client_ip: bool,
    ) -> None:
        self._limiter = limiter
        self._cache = cache
        self._settings = settings
        self._require_client_ip = require_client_ip

    async def check_login(self, *, client_ip: str | None, email: Email | None) -> None:
        try:
            if email is not None:
                await self._enforce_account_block(email)
            await self._enforce_ip_window(
                client_ip,
                _LOGIN_IP,
                limit=self._settings.login_per_ip,
                window_seconds=self._settings.login_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_register(self, *, client_ip: str | None) -> None:
        try:
            await self._enforce_ip_window(
                client_ip,
                _REGISTER_IP,
                limit=self._settings.register_per_ip,
                window_seconds=self._settings.register_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_oauth(self, *, client_ip: str | None) -> None:
        """`OAUTH_SPEC.md` O12: a finish may create an account and calls a provider, so it is
        budgeted like a registration and fails closed."""
        try:
            await self._enforce_ip_window(
                client_ip,
                _OAUTH_IP,
                limit=self._settings.oauth_per_ip,
                window_seconds=self._settings.oauth_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_email_dispatch(self, *, client_ip: str | None) -> None:
        """Fails closed: the cooldown that normally bounds these lives in the cache, so an
        outage would turn them into an unmetered way to mail a stranger."""
        try:
            await self._enforce_ip_window(
                client_ip,
                _EMAIL_IP,
                limit=self._settings.email_dispatch_per_ip,
                window_seconds=self._settings.email_dispatch_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_email_probe(self, *, client_ip: str | None) -> None:
        """Fails closed. The endpoint answers whether an address is registered, so without
        a working limiter it is an address-harvesting API rather than a funnel step."""
        try:
            await self._enforce_ip_window(
                client_ip,
                _PROBE_IP,
                limit=self._settings.email_probe_per_ip,
                window_seconds=self._settings.email_probe_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_refresh(self, *, client_ip: str | None) -> None:
        try:
            await self._enforce_ip_window(
                client_ip,
                _REFRESH_IP,
                limit=self._settings.refresh_per_ip,
                window_seconds=self._settings.refresh_window_seconds,
                require_ip=False,
            )
        except _DEPENDENCY_OUTAGES:
            logger.warning("Rate limiter unavailable; allowing refresh unthrottled")

    async def record_login_failure(self, *, email: Email | None) -> None:
        """Recorded for unknown addresses too. If only real accounts accumulated failures,
        the eventual 429 would reveal which addresses exist."""
        if email is None:
            return
        digest = _account_digest(email)
        try:
            failures = await self._cache.increment(
                _LOGIN_FAILURES.format(digest), self._settings.login_window_seconds
            )
            if failures >= self._settings.login_max_account_failures:
                await self._cache.set(
                    _LOGIN_BLOCK.format(digest), str(failures), self._penalty_for(failures)
                )
        except _DEPENDENCY_OUTAGES:
            logger.warning("Cache unavailable; a failed login went unrecorded")

    async def clear_login_failures(self, *, email: Email) -> None:
        digest = _account_digest(email)
        try:
            await self._cache.delete(_LOGIN_FAILURES.format(digest), _LOGIN_BLOCK.format(digest))
        except _DEPENDENCY_OUTAGES:
            logger.warning("Cache unavailable; login failures were not cleared")

    def _penalty_for(self, failures: int) -> int:
        # Shifted rather than raised, and the shift is capped, so a long-running attack
        # cannot make this build an astronomically large integer before min() discards it.
        overshoot = min(failures - self._settings.login_max_account_failures, 32)
        return min(
            self._settings.login_backoff_base_seconds << overshoot,
            self._settings.login_backoff_max_seconds,
        )

    async def _enforce_account_block(self, email: Email) -> None:
        key = _LOGIN_BLOCK.format(_account_digest(email))
        if await self._cache.get(key) is None:
            return
        raise TooManyRequestsError(_THROTTLED_MESSAGE, await self._cache.ttl(key) or 1)

    async def _enforce_ip_window(
        self,
        client_ip: str | None,
        template: str,
        *,
        limit: int,
        window_seconds: int,
        require_ip: bool = True,
    ) -> None:
        if client_ip is None:
            self._reject_or_skip_missing_ip(require_ip=require_ip)
            return
        decision = await self._limiter.consume(
            template.format(throttle_address(client_ip)), limit=limit, window_seconds=window_seconds
        )
        if not decision.allowed:
            raise TooManyRequestsError(_THROTTLED_MESSAGE, decision.retry_after_seconds)

    def _reject_or_skip_missing_ip(self, *, require_ip: bool) -> None:
        """Behind a proxy a missing address means deployment and config disagree, which must
        not silently disable the limit; without one it is just a peerless transport."""
        if self._require_client_ip and require_ip:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE)
        logger.warning("Client IP unresolved; applying no per-IP limit to this request")
