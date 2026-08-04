from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy import Engine
    from sqlalchemy.ext.asyncio import AsyncSession

REPO_ROOT = Path(__file__).resolve().parents[2]


def alembic_config(url: str) -> Config:
    """Both paths are absolute because alembic.ini resolves script_location against the cwd."""
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option(
        "script_location", str(REPO_ROOT / "src/app/infrastructure/persistence/migrations")
    )
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    with PostgresContainer("postgres:17-alpine", driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def migrated_url(postgres_url: str) -> str:
    command.upgrade(alembic_config(postgres_url), "head")
    return postgres_url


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
