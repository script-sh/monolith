from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.cache import CacheUnavailableError
from src.app.application.common.ports.rate_limiter import RateLimiterUnavailableError
from src.app.application.common.throttle_key import throttle_address
from src.app.core.errors.base import ServiceUnavailableError, TooManyRequestsError
from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import HandoffUnavailableError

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
_LOGIN_FAILURES_FROM: Final = "authn:login:fail:{}:{}"
_LOGIN_BLOCK_FROM: Final = "authn:login:block:{}:{}"
_HANDOFF_USER: Final = "handoff:user:{}"
_NO_ADDRESS: Final = "-"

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
    since possession of a rotating token with replay detection already guards it.

    Failures against an account are counted twice (`AUTH_HARDENING.md` D4a): per account **and
    address**, which blocks the guesser's own address after `login_max_account_failures` and
    leaves the owner, who is somewhere else, alone; and per account across every address, at
    the looser `login_max_global_account_failures`, which is what a guess spread over many
    addresses meets. A stranger needs that many addresses at once to lock an account out."""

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
                await self._enforce_account_block(email, client_ip)
            await self._enforce_ip_window(
                client_ip,
                _LOGIN_IP,
                limit=self._settings.login_per_ip,
                window_seconds=self._settings.login_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise ServiceUnavailableError(_UNAVAILABLE_MESSAGE) from exc

    async def check_account(self, *, client_ip: str | None, email: Email) -> None:
        """Only the account's blocks, for a proof asked of somebody already signed in: it
        spends no per-address login budget, which a whole office shares, yet a wrong proof is
        still a failure of the account that blocks its guesser."""
        try:
            await self._enforce_account_block(email, client_ip)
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

    async def check_handoff(self, *, user_id: int) -> None:
        """`AUTH_HARDENING.md` D27: a code is a credential for a whole session, so minting is
        budgeted per person and fails closed."""
        try:
            decision = await self._limiter.consume(
                _HANDOFF_USER.format(user_id),
                limit=self._settings.handoff_per_user,
                window_seconds=self._settings.handoff_window_seconds,
            )
        except _DEPENDENCY_OUTAGES as exc:
            raise HandoffUnavailableError from exc
        if not decision.allowed:
            raise TooManyRequestsError(_THROTTLED_MESSAGE, decision.retry_after_seconds)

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

    async def record_login_failure(self, *, email: Email | None, client_ip: str | None) -> None:
        """Recorded for unknown addresses too. If only real accounts accumulated failures,
        the eventual 429 would reveal which addresses exist."""
        if email is None:
            return
        digest = _account_digest(email)
        address = client_ip or _NO_ADDRESS
        window = self._settings.login_window_seconds
        try:
            from_here = await self._cache.increment(
                _LOGIN_FAILURES_FROM.format(digest, address), window
            )
            if from_here >= self._settings.login_max_account_failures:
                await self._block(
                    _LOGIN_BLOCK_FROM.format(digest, address),
                    from_here,
                    self._settings.login_max_account_failures,
                )
            overall = await self._cache.increment(_LOGIN_FAILURES.format(digest), window)
            if overall >= self._settings.login_max_global_account_failures:
                await self._block(
                    _LOGIN_BLOCK.format(digest),
                    overall,
                    self._settings.login_max_global_account_failures,
                )
        except _DEPENDENCY_OUTAGES:
            logger.warning("Cache unavailable; a failed login went unrecorded")

    async def clear_login_failures(self, *, email: Email, client_ip: str | None) -> None:
        """A correct credential resets the account's overall count and this address's own: it
        came from whoever holds the account. Other addresses' counts are not enumerable and
        simply run out with their window."""
        digest = _account_digest(email)
        address = client_ip or _NO_ADDRESS
        try:
            await self._cache.delete(
                _LOGIN_FAILURES.format(digest),
                _LOGIN_BLOCK.format(digest),
                _LOGIN_FAILURES_FROM.format(digest, address),
                _LOGIN_BLOCK_FROM.format(digest, address),
            )
        except _DEPENDENCY_OUTAGES:
            logger.warning("Cache unavailable; login failures were not cleared")

    async def _block(self, key: str, failures: int, threshold: int) -> None:
        await self._cache.set(key, str(failures), self._penalty_for(failures, threshold))

    def _penalty_for(self, failures: int, threshold: int) -> int:
        # Shifted rather than raised, and the shift is capped, so a long-running attack
        # cannot make this build an astronomically large integer before min() discards it.
        overshoot = min(failures - threshold, 32)
        return min(
            self._settings.login_backoff_base_seconds << overshoot,
            self._settings.login_backoff_max_seconds,
        )

    async def _enforce_account_block(self, email: Email, client_ip: str | None) -> None:
        digest = _account_digest(email)
        keys = (
            _LOGIN_BLOCK_FROM.format(digest, client_ip or _NO_ADDRESS),
            _LOGIN_BLOCK.format(digest),
        )
        blocked = [key for key in keys if await self._cache.get(key) is not None]
        if not blocked:
            return
        longest = max([await self._cache.ttl(key) or 1 for key in blocked])
        raise TooManyRequestsError(_THROTTLED_MESSAGE, longest)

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
