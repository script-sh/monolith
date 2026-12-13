from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.conftest import seed_system_rows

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
        # CASCADE reaches playbooks through their user_id, so this clears the whole graph -
        # and takes the migration-seeded ghost with it, which has to go back.
        #
        # `steps` is listed explicitly because nothing references a user, so CASCADE never
        # reaches it and rows would leak from one test into the next. `modules` is
        # deliberately NOT listed: it is seeded by the migration, and truncating it makes
        # every subsequent mint fail on the module lookup.
        connection.execute(
            text("TRUNCATE refresh_tokens, users, steps, organizations RESTART IDENTITY CASCADE")
        )
        seed_system_rows(connection)

    async_engine = create_async_engine(migrated_url)
    factory = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        async with factory() as opened:
            yield opened
    finally:
        await async_engine.dispose()
