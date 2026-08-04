from __future__ import annotations

import pytest
from pydantic import SecretStr

from src.app.application.users.services.session_issuer import SessionIssuer
from src.app.core.config.settings import SecuritySettings
from src.app.infrastructure.security.jwt_provider import JwtTokenService
from tests.unit.application.fakes import (
    FakePasswordHasher,
    FakeRefreshTokenRepository,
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
    return JwtTokenService(
        SecuritySettings(_env_file=None, JWT_SECRET_KEY=SecretStr("t" * 32))
    )


@pytest.fixture
def sessions(
    tokens: JwtTokenService, refresh_tokens: FakeRefreshTokenRepository
) -> SessionIssuer:
    return SessionIssuer(tokens, refresh_tokens)
