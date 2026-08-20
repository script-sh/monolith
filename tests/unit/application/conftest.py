from __future__ import annotations

import pytest
from pydantic import SecretStr

from src.app.application.common.ports.one_time_token import OneTimeTokens, TokenPurpose
from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.application.users.services.account_mailer import AccountMailer
from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.application.users.services.username_policy import UsernamePolicy
from src.app.core.config.settings import (
    EmailSettings,
    SecuritySettings,
    ThrottleSettings,
    TokenTtlSettings,
)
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
    return AccessRevoker(tokens, denylist, 900)


class FakeOneTimeTokens(OneTimeTokens):
    def __init__(self) -> None:
        self.issued: dict[str, tuple[TokenPurpose, str]] = {}
        self.counter = 0

    async def issue(self, purpose: TokenPurpose, subject: str, ttl_seconds: int) -> str:
        self.counter += 1
        token = f"token-{self.counter}"
        self.issued[token] = (purpose, subject)
        return token

    async def consume(self, purpose: TokenPurpose, token: str) -> str | None:
        entry = self.issued.get(token)
        if entry is None or entry[0] is not purpose:
            return None
        del self.issued[token]
        return entry[1]


class RecordingEmailSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, *, to: str, subject: str, body: str) -> None:
        self.sent.append((to, body))


@pytest.fixture
def one_time_tokens() -> FakeOneTimeTokens:
    return FakeOneTimeTokens()


@pytest.fixture
def sender() -> RecordingEmailSender:
    return RecordingEmailSender()


@pytest.fixture
def mailer(
    one_time_tokens: FakeOneTimeTokens, sender: RecordingEmailSender, cache: FakeCache
) -> AccountMailer:
    return AccountMailer(
        one_time_tokens,
        sender,  # type: ignore[arg-type]
        cache,
        EmailSettings(_env_file=None),
        TokenTtlSettings(_env_file=None),
    )


@pytest.fixture
def usernames(users: FakeUserRepository) -> UsernamePolicy:
    return UsernamePolicy(users)
