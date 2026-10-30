"""The pull counter against real Postgres, where concurrent increments actually race."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.infrastructure.persistence.sqlalchemy.repositories.pull_stats_repository import (
    SqlAlchemyPullCounter,
    SqlAlchemyPullStatsRepository,
)
from tests.integration._playbook_factory import insert_user
from tests.integration.test_purge_with_playbooks import _playbook_for

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

PULLS = 25
NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)


async def current_version(session: AsyncSession, playbook_id: str) -> VersionId:
    found = await session.scalar(
        text("SELECT current_version_id FROM playbooks WHERE id = :id"), {"id": playbook_id}
    )
    assert isinstance(found, UUID)
    return VersionId(found)


async def test_concurrent_pulls_are_each_counted_exactly_once(
    session: AsyncSession, migrated_url: str
) -> None:
    """Every record on its own connection, all at once. Reading the count and writing it back
    would lose increments here; the single upsert cannot."""
    owner = await insert_user(session, "counter@example.com", "counteruser")
    playbook_id = await _playbook_for(session, owner, "Counted")
    version_id = await current_version(session, playbook_id)

    engine = create_async_engine(migrated_url, pool_size=PULLS, max_overflow=0)
    try:
        counter = SqlAlchemyPullCounter(async_sessionmaker(engine, expire_on_commit=False))
        await asyncio.gather(
            *(counter.record(version_id, NOW + timedelta(seconds=index)) for index in range(PULLS))
        )
    finally:
        await engine.dispose()

    stats = SqlAlchemyPullStatsRepository(session)
    by_version = await stats.for_versions([version_id])
    by_playbook = await stats.for_playbooks([PlaybookId(UUID(playbook_id))])

    assert by_version[version_id].count == PULLS
    assert by_playbook[PlaybookId(UUID(playbook_id))].count == PULLS


async def test_a_late_finishing_pull_does_not_move_the_last_pull_backwards(
    session: AsyncSession, migrated_url: str
) -> None:
    owner = await insert_user(session, "late@example.com", "lateuser")
    version_id = await current_version(session, await _playbook_for(session, owner, "Late"))

    engine = create_async_engine(migrated_url)
    try:
        counter = SqlAlchemyPullCounter(async_sessionmaker(engine, expire_on_commit=False))
        await counter.record(version_id, NOW)
        await counter.record(version_id, NOW - timedelta(minutes=5))
    finally:
        await engine.dispose()

    stats = (await SqlAlchemyPullStatsRepository(session).for_versions([version_id]))[version_id]
    assert (stats.count, stats.last_pulled_at) == (2, NOW)
