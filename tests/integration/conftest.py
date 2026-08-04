from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy import Engine
    from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture(scope="session")
def engine(migrated_url: str) -> Iterator[Engine]:
    """One shared engine, disposed at the end; a per-test engine would leak its pool."""
    created = create_engine(migrated_url)
    try:
        yield created
    finally:
        created.dispose()


@pytest.fixture
async def session(migrated_url: str, engine: Engine) -> AsyncIterator[AsyncSession]:
    """Truncates first so each test starts empty, and identities restart predictably."""
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE refresh_tokens, users RESTART IDENTITY CASCADE"))

    async_engine = create_async_engine(migrated_url)
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        async with factory() as opened:
            yield opened
    finally:
        await async_engine.dispose()
