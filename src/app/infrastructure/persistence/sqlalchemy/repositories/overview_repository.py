from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import case, func, select

from src.app.domain.playbooks.projections import (
    Overview,
    PlaybookPulls,
    PullStats,
    RecentPlaybook,
)
from src.app.domain.playbooks.repositories.overview_repository import OverviewRepository
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import (
    PlaybookTagModel,
    VersionPullStatsModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId


class SqlAlchemyOverviewRepository(OverviewRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_workspace(self, workspace_id: WorkspaceId, *, top: int) -> Overview:
        live = (
            PlaybookModel.workspace_id == workspace_id.value,
            PlaybookModel.deleted_at.is_(None),
        )

        playbooks, private = (
            await self._session.execute(
                select(
                    func.count(),
                    func.count(case((PlaybookModel.visibility == Visibility.PRIVATE.value, 1))),
                ).where(*live)
            )
        ).one()
        versions = await self._session.scalar(
            select(func.count())
            .select_from(PlaybookVersionModel)
            .join(PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id)
            .where(*live)
        )
        tags = await self._session.scalar(
            select(func.count(func.distinct(PlaybookTagModel.tag)))
            .join(PlaybookModel, PlaybookModel.id == PlaybookTagModel.playbook_id)
            .where(*live)
        )

        per_playbook = (
            select(
                PlaybookModel.id.label("id"),
                PlaybookModel.title.label("title"),
                func.sum(VersionPullStatsModel.pull_count).label("pulled"),
                func.max(VersionPullStatsModel.last_pulled_at).label("last"),
            )
            .join(PlaybookVersionModel, PlaybookVersionModel.playbook_id == PlaybookModel.id)
            .join(
                VersionPullStatsModel, VersionPullStatsModel.version_id == PlaybookVersionModel.id
            )
            .where(*live)
            .group_by(PlaybookModel.id, PlaybookModel.title)
            .subquery()
        )
        total, last = (
            await self._session.execute(
                select(
                    func.coalesce(func.sum(per_playbook.c.pulled), 0), func.max(per_playbook.c.last)
                )
            )
        ).one()
        most_pulled = (
            await self._session.execute(
                select(per_playbook.c.id, per_playbook.c.title, per_playbook.c.pulled)
                .order_by(per_playbook.c.pulled.desc(), per_playbook.c.id)
                .limit(top)
            )
        ).all()
        recent = (
            await self._session.execute(
                select(PlaybookModel.id, PlaybookModel.title, PlaybookModel.updated_at)
                .where(*live)
                .order_by(PlaybookModel.updated_at.desc(), PlaybookModel.id.desc())
                .limit(top)
            )
        ).all()

        return Overview(
            playbooks=int(playbooks),
            private=int(private),
            versions=int(versions or 0),
            tags=int(tags or 0),
            pulls=PullStats(count=int(total), last_pulled_at=last),
            most_pulled=tuple(
                PlaybookPulls(id=row.id, title=row.title, count=int(row.pulled))
                for row in most_pulled
            ),
            recently_updated=tuple(
                RecentPlaybook(id=row.id, title=row.title, updated_at=row.updated_at)
                for row in recent
            ),
        )
