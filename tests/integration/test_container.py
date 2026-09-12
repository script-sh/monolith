"""Resolving every use case here means incomplete wiring fails in CI, not at runtime.

The list is DISCOVERED rather than written out. A hand-maintained one only covers what
somebody remembered to add, and this one had already drifted - six entries against eleven
use cases - which is exactly the gap it exists to close.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from dishka import Scope
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.app.application.common.ports.cache import Cache
from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.application.common.ports.rate_limiter import RateLimiter
from src.app.application.common.ports.token_denylist import TokenDenylist
from src.app.application.common.ports.token_service import TokenService
from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.core.di.container import make_container
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.domain.steps.repositories.step_repository import StepRepository
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from tests.conftest import settings_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from dishka import AsyncContainer

pytestmark = pytest.mark.integration


def _discover_use_cases() -> list[type]:
    """Every class defined under an application `use_cases` package that has an execute().

    Discovery rather than a literal list, so wiring a new use case is not something anyone
    has to remember to mirror here.
    """
    root = Path(__file__).resolve().parents[2] / "src" / "app" / "application"
    found: dict[str, type] = {}
    for path in sorted(root.glob("*/use_cases/*.py")):
        if path.name == "__init__.py":
            continue
        module_name = ".".join(path.relative_to(root.parents[2]).with_suffix("").parts)
        module = import_module(module_name)
        for name, member in vars(module).items():
            if (
                isinstance(member, type)
                and member.__module__ == module_name
                and not name.startswith("_")
                and callable(getattr(member, "execute", None))
            ):
                found[name] = member
    return [found[name] for name in sorted(found)]


USE_CASES = _discover_use_cases()


@pytest.fixture
async def container(
    migrated_url: str, redis_endpoint: tuple[str, int]
) -> AsyncIterator[AsyncContainer]:
    host, port = redis_endpoint
    built = make_container(settings_for(migrated_url, redis_host=host, redis_port=port))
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
        assert isinstance(await request_scope.get(Cache), Cache)
        assert isinstance(await request_scope.get(RateLimiter), RateLimiter)
        assert isinstance(await request_scope.get(TokenDenylist), TokenDenylist)
        assert isinstance(await request_scope.get(PlaybookRepository), PlaybookRepository)
        assert isinstance(await request_scope.get(VersionRepository), VersionRepository)
        assert isinstance(await request_scope.get(StepRepository), StepRepository)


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
