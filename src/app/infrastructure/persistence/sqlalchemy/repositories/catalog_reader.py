"""The catalog read model (`CATALOG_SPEC.md` L3-L5), one query per page."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, Final

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import aliased

from src.app.application.common.ports.catalog_reader import (
    CatalogItem,
    CatalogReader,
    CatalogSort,
)
from src.app.domain.playbooks.repositories.approval_repository import ApprovalState
from src.app.infrastructure.persistence.sqlalchemy.models.catalog_model import CatalogListingModel
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import PlaybookTagModel
from src.app.infrastructure.persistence.sqlalchemy.models.machine_model import PullEventModel
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import VersionApprovalModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import WorkspaceModel

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.catalog_reader import CatalogQuery

POPULAR_WINDOW: Final = timedelta(days=30)
_PUBLIC: Final = "public"


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SqlAlchemyCatalogReader(CatalogReader):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _base(self, now: datetime) -> Select[Any]:
        playbook = PlaybookModel
        version = PlaybookVersionModel
        fork = aliased(PlaybookModel)
        forked_version = aliased(PlaybookVersionModel)
        steps = (
            select(func.count())
            .where(PlaybookVersionStepModel.version_id == version.id)
            .scalar_subquery()
        )
        tags = (
            select(func.coalesce(func.array_agg(PlaybookTagModel.tag), []))
            .where(PlaybookTagModel.playbook_id == playbook.id)
            .scalar_subquery()
        )
        pulls = (
            select(func.count())
            .where(
                PullEventModel.playbook_id == playbook.id,
                PullEventModel.pulled_at >= now - POPULAR_WINDOW,
            )
            .scalar_subquery()
        )
        forks = (
            select(func.count())
            .select_from(fork)
            .join(forked_version, forked_version.id == fork.forked_from_version_id)
            .where(
                forked_version.playbook_id == playbook.id,
                fork.deleted_at.is_(None),
                fork.visibility == _PUBLIC,
            )
            .scalar_subquery()
        )
        return (
            select(
                playbook.id.label("playbook_id"),
                playbook.title,
                WorkspaceModel.kind.label("author_kind"),
                func.coalesce(UserModel.username, WorkspaceModel.name).label("author_name"),
                tags.label("tags"),
                version.targets,
                version.id.label("version_id"),
                version.version_number,
                steps.label("step_count"),
                version.created_at.label("published_at"),
                pulls.label("pulls_30d"),
                forks.label("forks"),
            )
            .select_from(CatalogListingModel)
            .join(playbook, playbook.id == CatalogListingModel.playbook_id)
            .join(WorkspaceModel, WorkspaceModel.id == playbook.workspace_id)
            .join(version, version.id == playbook.current_version_id)
            .join(CompiledScriptModel, CompiledScriptModel.version_id == version.id)
            .outerjoin(UserModel, UserModel.id == WorkspaceModel.personal_owner_id)
            .outerjoin(VersionApprovalModel, VersionApprovalModel.version_id == version.id)
            .where(
                playbook.deleted_at.is_(None),
                playbook.visibility == _PUBLIC,
                WorkspaceModel.deleted_at.is_(None),
                version.revoked_at.is_(None),
                or_(
                    VersionApprovalModel.version_id.is_(None),
                    VersionApprovalModel.state == ApprovalState.APPROVED.value,
                ),
            )
        )

    async def search(self, query: CatalogQuery, now: datetime) -> tuple[list[CatalogItem], int]:
        base = self._base(now)
        conditions: list[ColumnElement[bool]] = []
        if query.q:
            conditions.append(PlaybookModel.title.ilike(_like(query.q), escape="\\"))
        if query.tag:
            conditions.append(
                select(PlaybookTagModel.playbook_id)
                .where(
                    PlaybookTagModel.playbook_id == PlaybookModel.id,
                    PlaybookTagModel.tag == query.tag,
                )
                .exists()
            )
        if query.os_target:
            conditions.append(PlaybookVersionModel.targets.contains([query.os_target]))
        if query.author:
            conditions.append(UserModel.username == query.author)
        filtered = base.where(and_(*conditions)) if conditions else base
        total = await self._session.scalar(select(func.count()).select_from(filtered.subquery()))
        order = (
            [filtered.selected_columns.pulls_30d.desc()]
            if query.sort is CatalogSort.POPULAR
            else []
        )
        rows = await self._session.execute(
            filtered.order_by(*order, PlaybookVersionModel.created_at.desc(), PlaybookModel.id)
            .limit(query.limit)
            .offset(query.offset)
        )
        return [_item(row) for row in rows], int(total or 0)

    async def item(self, playbook_id: UUID, now: datetime) -> CatalogItem | None:
        row = (
            await self._session.execute(self._base(now).where(PlaybookModel.id == playbook_id))
        ).first()
        return None if row is None else _item(row)


def _item(row: Any) -> CatalogItem:
    return CatalogItem(
        playbook_id=row.playbook_id,
        title=row.title,
        author_kind=row.author_kind,
        author_name=row.author_name,
        tags=tuple(sorted(row.tags)),
        targets=tuple(row.targets),
        version_id=row.version_id,
        version_number=row.version_number,
        step_count=row.step_count,
        published_at=row.published_at,
        pulls_30d=row.pulls_30d,
        forks=row.forks,
    )
