from __future__ import annotations

import pytest
from pydantic import SecretStr

from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.core.config.settings import SecuritySettings, ThrottleSettings
from src.app.infrastructure.security.jwt_provider import JwtTokenService
from tests.unit.application.fakes import (
    FakeCache,
    FakePasswordHasher,
    FakeRateLimiter,
    FakeRefreshTokenRepository,
    FakeTokenDenylist,
    FakeUnitOfWork,
    FakeUserRepository,
)


@pytest.fixture
def users() -> FakeUserRepository:
    return FakeUserRepository()


@pytest.fixture
def refresh_tokens() -> FakeRefreshTokenRepository:
    return FakeRefreshTokenRepository()


@pytest.fixture
def hasher() -> FakePasswordHasher:
    return FakePasswordHasher()


@pytest.fixture
def unit_of_work() -> FakeUnitOfWork:
    return FakeUnitOfWork()


@pytest.fixture
def tokens() -> JwtTokenService:
    """A real token service: the use cases depend on genuine encode/decode behaviour."""
    return JwtTokenService(SecuritySettings(_env_file=None, JWT_SECRET_KEY=SecretStr("t" * 32)))


@pytest.fixture
def sessions(tokens: JwtTokenService, refresh_tokens: FakeRefreshTokenRepository) -> SessionIssuer:
    return SessionIssuer(tokens, refresh_tokens)


@pytest.fixture
def cache() -> FakeCache:
    return FakeCache()


@pytest.fixture
def limiter() -> FakeRateLimiter:
    return FakeRateLimiter()


@pytest.fixture
def throttle_settings() -> ThrottleSettings:
    return ThrottleSettings(_env_file=None)


@pytest.fixture
def throttle(
    limiter: FakeRateLimiter, cache: FakeCache, throttle_settings: ThrottleSettings
) -> AuthThrottle:
    """The real policy over fakes, so the use-case tests exercise genuine throttling."""
    return AuthThrottle(limiter, cache, throttle_settings, require_client_ip=False)


@pytest.fixture
def denylist() -> FakeTokenDenylist:
    return FakeTokenDenylist()


@pytest.fixture
def access_revoker(tokens: JwtTokenService, denylist: FakeTokenDenylist) -> AccessRevoker:
    return AccessRevoker(tokens, denylist)
