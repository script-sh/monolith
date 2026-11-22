from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import SecretStr

from src.app.application.common.ports.mfa_challenges import MfaChallenges
from src.app.application.common.ports.one_time_token import OneTimeTokens, TokenPurpose
from src.app.application.common.ports.secret_box import NoSecretBox
from src.app.application.users.services.access_revoker import AccessRevoker
from src.app.application.users.services.account_mailer import AccountMailer
from src.app.application.users.services.auth_throttle import AuthThrottle
from src.app.application.users.services.first_verification import FirstVerification
from src.app.application.users.services.second_factor import SecondFactor
from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.application.users.services.username_policy import UsernamePolicy
from src.app.core.config.settings import (
    EmailSettings,
    SecuritySettings,
    ThrottleSettings,
    TokenTtlSettings,
)
from src.app.domain.users.mfa.repository import MfaRecord, MfaRepository
from src.app.infrastructure.security.jwt_provider import JwtTokenService
from tests.unit.application.fakes import (
    FakeApiTokenRepository,
    FakeCache,
    FakeIdentityRepository,
    FakePasswordHasher,
    FakeRateLimiter,
    FakeRefreshTokenRepository,
    FakeTokenDenylist,
    FakeUnitOfWork,
    FakeUserRepository,
)

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId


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


class NoMfa(MfaRepository):
    """Nobody here has a second factor; `tests/e2e/test_mfa.py` covers those who do."""

    def __init__(self) -> None:
        self.deleted: list[UserId] = []

    async def get(self, user_id: UserId) -> MfaRecord | None:
        return None

    async def save_pending(self, user_id: UserId, ciphertext: bytes) -> None:
        raise NotImplementedError

    async def enable(self, user_id: UserId, at: datetime, step: int, digests: list[str]) -> None:
        raise NotImplementedError

    async def advance(self, user_id: UserId, step: int) -> bool:
        raise NotImplementedError

    async def spend_recovery_code(self, user_id: UserId, digest: str, at: datetime) -> bool:
        raise NotImplementedError

    async def replace_recovery_codes(self, user_id: UserId, digests: list[str]) -> None:
        raise NotImplementedError

    async def recovery_codes_left(self, user_id: UserId) -> int:
        raise NotImplementedError

    async def delete(self, user_id: UserId) -> None:
        self.deleted.append(user_id)


class NoChallenges(MfaChallenges):
    async def issue(self, subject: str, ttl_seconds: int) -> str:
        raise NotImplementedError

    async def subject(self, token: str) -> str | None:
        raise NotImplementedError

    async def fail(self, token: str, limit: int) -> None:
        raise NotImplementedError

    async def spend(self, token: str) -> bool:
        raise NotImplementedError


@pytest.fixture
def mfa() -> NoMfa:
    return NoMfa()


@pytest.fixture
def second_factor(sessions: SessionIssuer, mfa: NoMfa) -> SecondFactor:
    return SecondFactor(mfa, NoSecretBox(), NoChallenges(), sessions)


@pytest.fixture
def identities() -> FakeIdentityRepository:
    return FakeIdentityRepository()


@pytest.fixture
def api_tokens() -> FakeApiTokenRepository:
    return FakeApiTokenRepository()


@pytest.fixture
def first_verification(
    identities: FakeIdentityRepository,
    api_tokens: FakeApiTokenRepository,
    mfa: NoMfa,
    refresh_tokens: FakeRefreshTokenRepository,
    access_revoker: AccessRevoker,
) -> FirstVerification:
    return FirstVerification(identities, api_tokens, mfa, refresh_tokens, access_revoker)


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
