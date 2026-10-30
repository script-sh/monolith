from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, func, insert, select

from src.app.domain.playbooks.projections import TagCount
from src.app.domain.playbooks.repositories.tag_repository import TagRepository
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import PlaybookTagModel
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import PlaybookModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.value_objects import WorkspaceId


class SqlAlchemyTagRepository(TagRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def for_playbooks(self, ids: Sequence[PlaybookId]) -> dict[PlaybookId, tuple[str, ...]]:
        rows = await self._session.execute(
            select(PlaybookTagModel.playbook_id, PlaybookTagModel.tag)
            .where(PlaybookTagModel.playbook_id.in_([playbook_id.value for playbook_id in ids]))
            .order_by(PlaybookTagModel.playbook_id, PlaybookTagModel.tag)
        )
        found: dict[PlaybookId, list[str]] = {}
        for playbook_id, tag in rows.all():
            found.setdefault(PlaybookId(playbook_id), []).append(tag)
        return {playbook_id: tuple(tags) for playbook_id, tags in found.items()}

    async def replace(self, playbook_id: PlaybookId, tags: Sequence[str]) -> None:
        await self._session.execute(
            delete(PlaybookTagModel).where(PlaybookTagModel.playbook_id == playbook_id.value)
        )
        if tags:
            await self._session.execute(
                insert(PlaybookTagModel),
                [{"playbook_id": playbook_id.value, "tag": tag} for tag in tags],
            )

    async def counts_in(self, workspace_id: WorkspaceId) -> list[TagCount]:
        rows = await self._session.execute(
            select(PlaybookTagModel.tag, func.count())
            .join(PlaybookModel, PlaybookModel.id == PlaybookTagModel.playbook_id)
            .where(
                PlaybookModel.workspace_id == workspace_id.value, PlaybookModel.deleted_at.is_(None)
            )
            .group_by(PlaybookTagModel.tag)
            .order_by(PlaybookTagModel.tag)
        )
        return [TagCount(tag=tag, count=count) for tag, count in rows.all()]
