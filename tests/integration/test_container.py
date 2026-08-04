"""Resolving every use case here means incomplete wiring fails in CI, not at runtime."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from dishka import Scope
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.application.common.ports.token_service import TokenService
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.users.use_cases.authenticate_user import AuthenticateUser
from src.app.application.users.use_cases.get_user import GetUser
from src.app.application.users.use_cases.logout import Logout
from src.app.application.users.use_cases.logout_everywhere import LogoutEverywhere
from src.app.application.users.use_cases.refresh_session import RefreshSession
from src.app.application.users.use_cases.register_user import RegisterUser
from src.app.core.config.settings import DatabaseSettings, Settings
from src.app.core.di.container import make_container
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from dishka import AsyncContainer

pytestmark = pytest.mark.integration

USE_CASES = [
    RegisterUser,
    AuthenticateUser,
    RefreshSession,
    Logout,
    LogoutEverywhere,
    GetUser,
]


def settings_for(url: str) -> Settings:
    """Rebuilt from the container URL, since testcontainers picks a random host port."""
    _, _, credentials_and_host = url.partition("://")
    credentials, _, host_and_db = credentials_and_host.partition("@")
    user, _, password = credentials.partition(":")
    host_port, _, database = host_and_db.partition("/")
    host, _, port = host_port.partition(":")
    return Settings(
        _env_file=None,
        JWT_SECRET_KEY=SecretStr("c" * 32),
        BCRYPT_ROUNDS=4,
        database=DatabaseSettings(
            _env_file=None,
            POSTGRES_HOST=host,
            POSTGRES_PORT=int(port),
            POSTGRES_USER=user,
            POSTGRES_PASSWORD=SecretStr(password),
            POSTGRES_DB=database,
        ),
    )


@pytest.fixture
async def container(migrated_url: str) -> AsyncIterator[AsyncContainer]:
    built = make_container(settings_for(migrated_url))
    try:
        yield built
    finally:
        await built.close()


@pytest.mark.parametrize("use_case", USE_CASES, ids=lambda case: case.__name__)
async def test_every_use_case_resolves(container: AsyncContainer, use_case: type) -> None:
    async with container(scope=Scope.REQUEST) as request_scope:
        assert isinstance(await request_scope.get(use_case), use_case)


async def test_the_ports_resolve_to_their_adapters(container: AsyncContainer) -> None:
    async with container(scope=Scope.REQUEST) as request_scope:
        assert isinstance(await request_scope.get(UserRepository), UserRepository)
        assert isinstance(await request_scope.get(RefreshTokenRepository), RefreshTokenRepository)
        assert isinstance(await request_scope.get(UnitOfWork), UnitOfWork)
        assert isinstance(await request_scope.get(PasswordHasher), PasswordHasher)
        assert isinstance(await request_scope.get(TokenService), TokenService)


async def test_one_request_shares_a_single_session(container: AsyncContainer) -> None:
    """Repositories and the unit of work must enlist in the same transaction, or a
    rollback would leave half the work committed."""
    async with container(scope=Scope.REQUEST) as request_scope:
        first = await request_scope.get(AsyncSession)
        second = await request_scope.get(AsyncSession)

        assert first is second


async def test_separate_requests_get_separate_sessions(container: AsyncContainer) -> None:
    async with container(scope=Scope.REQUEST) as first_request:
        first = await first_request.get(AsyncSession)
    async with container(scope=Scope.REQUEST) as second_request:
        second = await second_request.get(AsyncSession)

    assert first is not second


async def test_the_engine_is_shared_across_requests(container: AsyncContainer) -> None:
    """A per-request engine would open a new connection pool on every call."""
    async with container(scope=Scope.REQUEST) as first_request:
        first = await first_request.get(AsyncEngine)
    async with container(scope=Scope.REQUEST) as second_request:
        second = await second_request.get(AsyncEngine)

    assert first is second


async def test_closing_the_container_disposes_the_engine(migrated_url: str) -> None:
    """Otherwise every reload or test would leak a connection pool. dispose() swaps in a
    fresh pool, so the old one changing identity is the observable proof it ran."""
    built = make_container(settings_for(migrated_url))
    async with built(scope=Scope.REQUEST) as request_scope:
        session = await request_scope.get(AsyncSession)
        await session.connection()
    engine = await built.get(AsyncEngine)
    pool_before = engine.pool

    await built.close()

    assert engine.pool is not pool_before


async def test_a_resolved_session_can_reach_the_database(container: AsyncContainer) -> None:
    async with container(scope=Scope.REQUEST) as request_scope:
        users = await request_scope.get(UserRepository)
        from src.app.domain.users.value_objects.email import Email

        assert await users.get_by_email(Email("nobody@example.com")) is None
