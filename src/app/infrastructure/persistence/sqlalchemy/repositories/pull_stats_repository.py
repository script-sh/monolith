from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from src.app.application.common.ports.pull_counter import PullCounter
from src.app.domain.playbooks.projections import PullStats
from src.app.domain.playbooks.repositories.pull_stats_repository import PullStatsRepository
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import (
    VersionPullStatsModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class SqlAlchemyPullStatsRepository(PullStatsRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_versions(self, ids: Sequence[VersionId]) -> dict[VersionId, PullStats]:
        rows = await self._session.scalars(
            select(VersionPullStatsModel).where(
                VersionPullStatsModel.version_id.in_([version_id.value for version_id in ids])
            )
        )
        return {
            VersionId(row.version_id): PullStats(
                count=row.pull_count, last_pulled_at=row.last_pulled_at
            )
            for row in rows
        }

    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, PullStats]:
        rows = await self._session.execute(
            select(
                PlaybookVersionModel.playbook_id,
                func.sum(VersionPullStatsModel.pull_count),
                func.max(VersionPullStatsModel.last_pulled_at),
            )
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionPullStatsModel.version_id)
            .where(PlaybookVersionModel.playbook_id.in_([playbook_id.value for playbook_id in ids]))
            .group_by(PlaybookVersionModel.playbook_id)
        )
        return {
            PlaybookId(playbook_id): PullStats(count=int(total), last_pulled_at=last)
            for playbook_id, total, last in rows.all()
        }


class SqlAlchemyPullCounter(PullCounter):
    """A session of its own per call, committed at once. Borrowing the request's session would
    mean committing a transaction the pull path otherwise never commits, and a failed insert
    would leave that session aborted for anything read after it."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(self, version_id: VersionId, at: datetime) -> None:
        """One statement, so concurrent pulls cannot lose an increment the way reading the count
        and writing it back would. `greatest` keeps a slow request that finishes late from
        moving `last_pulled_at` backwards."""
        statement = insert(VersionPullStatsModel).values(
            version_id=version_id.value, pull_count=1, last_pulled_at=at
        )
        statement = statement.on_conflict_do_update(
            index_elements=[VersionPullStatsModel.version_id],
            set_={
                "pull_count": VersionPullStatsModel.pull_count + 1,
                "last_pulled_at": func.greatest(
                    VersionPullStatsModel.last_pulled_at, statement.excluded.last_pulled_at
                ),
            },
        )
        async with self._session_factory.begin() as session:
            await session.execute(statement)
