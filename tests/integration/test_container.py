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

from src.app.core.di.container import make_container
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


async def test_every_use_case_resolves(container: AsyncContainer) -> None:
    unresolved: list[str] = []
    async with container(scope=Scope.REQUEST) as request_scope:
        for use_case in USE_CASES:
            try:
                resolved: object = await request_scope.get(use_case)
            except Exception as error:
                unresolved.append(f"{use_case.__name__}: {error!r}")
                continue
            if not isinstance(resolved, use_case):
                unresolved.append(f"{use_case.__name__}: resolved to {type(resolved).__name__}")

    assert USE_CASES
    assert unresolved == [], "\n".join(unresolved)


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
