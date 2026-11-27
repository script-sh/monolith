from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select

from src.app.domain.playbooks.projections import VersionListing
from src.app.domain.playbooks.repositories.version_repository import VersionRepository
from src.app.infrastructure.persistence.sqlalchemy.mappers.playbook_mapper import (
    playbook_to_domain,
    version_steps_to_models,
    version_to_domain,
    version_to_model,
)
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.playbooks.value_objects.short_id import ShortId


class SqlAlchemyVersionRepository(VersionRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, version: PlaybookVersion) -> None:
        self._session.add(version_to_model(version))
        await self._session.flush()
        for step in version_steps_to_models(version):
            self._session.add(step)
        await self._session.flush()

    async def get_current(self, playbook_id: PlaybookId) -> PlaybookVersion | None:
        model = await self._session.scalar(
            select(PlaybookVersionModel)
            .join(PlaybookModel, PlaybookModel.current_version_id == PlaybookVersionModel.id)
            .where(PlaybookModel.id == playbook_id.value)
        )
        return await self._with_steps(model) if model else None

    async def get_with_playbook(
        self, version_id: VersionId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        """One query. The playbook is needed for the ownership check, and fetching it in a
        second round trip would be a race as well as a cost."""
        row = (
            await self._session.execute(
                select(PlaybookVersionModel, PlaybookModel)
                .join(PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id)
                .where(
                    PlaybookVersionModel.id == version_id.value,
                    PlaybookModel.deleted_at.is_(None),
                )
            )
        ).first()
        if row is None:
            return None
        version_model, playbook_model = row
        return await self._with_steps(version_model), playbook_to_domain(playbook_model)

    async def for_pull(self, version_id: VersionId) -> tuple[PlaybookVersion, Playbook] | None:
        return await self._pull_row(PlaybookVersionModel.id == version_id.value)

    async def current_for_pull(
        self, playbook_id: PlaybookId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        return await self._pull_row(
            PlaybookModel.id == playbook_id.value,
            PlaybookModel.current_version_id == PlaybookVersionModel.id,
        )

    async def for_pull_by_short(self, short_id: ShortId) -> tuple[PlaybookVersion, Playbook] | None:
        return await self._pull_row(PlaybookVersionModel.short_id == short_id.value)

    async def current_for_pull_by_short(
        self, short_id: ShortId
    ) -> tuple[PlaybookVersion, Playbook] | None:
        return await self._pull_row(
            PlaybookModel.short_id == short_id.value,
            PlaybookModel.current_version_id == PlaybookVersionModel.id,
        )

    async def _pull_row(
        self, *where: ColumnElement[bool]
    ) -> tuple[PlaybookVersion, Playbook] | None:
        """No `deleted_at IS NULL`, unlike every owner-facing read in this class. The pull path
        has to see a deleted playbook's versions in order to answer 410 for them.
        """
        row = (
            await self._session.execute(
                select(PlaybookVersionModel, PlaybookModel)
                .join(PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id)
                .where(*where)
            )
        ).first()
        if row is None:
            return None
        version_model, playbook_model = row
        # Deliberately not `_with_steps`: a pull needs the version's id and revoked_at and the
        # playbook's access columns, and nothing else. Loading up to 256 assembly rows to throw
        # them away would make an unauthenticated endpoint do work for no reason.
        return version_to_domain(version_model, []), playbook_to_domain(playbook_model)

    async def next_version_number(self, playbook_id: PlaybookId) -> int:
        """Only correct while the caller holds the playbook row lock. The unique constraint on
        (playbook_id, version_number) is the backstop, and it deliberately has no domain
        error mapped to it: reaching it means the lock was not held, which is a defect here
        rather than anything a caller did, so the right answer is a logged 500."""
        highest = await self._session.scalar(
            select(func.max(PlaybookVersionModel.version_number)).where(
                PlaybookVersionModel.playbook_id == playbook_id.value
            )
        )
        return (highest or 0) + 1

    async def list_for_playbook(
        self, playbook_id: PlaybookId, limit: int, offset: int
    ) -> tuple[list[VersionListing], int]:
        step_counts = (
            select(
                PlaybookVersionStepModel.version_id.label("version_id"),
                func.count().label("step_count"),
            )
            .group_by(PlaybookVersionStepModel.version_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(
                PlaybookVersionModel,
                func.coalesce(step_counts.c.step_count, 0),
                # One outer join rather than a lookup per row: whether a version is servable
                # is just whether its compiled script exists.
                CompiledScriptModel.version_id.is_not(None),
            )
            .outerjoin(step_counts, step_counts.c.version_id == PlaybookVersionModel.id)
            .outerjoin(
                CompiledScriptModel,
                CompiledScriptModel.version_id == PlaybookVersionModel.id,
            )
            .where(PlaybookVersionModel.playbook_id == playbook_id.value)
            .order_by(PlaybookVersionModel.version_number.desc())
            .limit(limit)
            .offset(offset)
        )
        total = await self._session.scalar(
            select(func.count())
            .select_from(PlaybookVersionModel)
            .where(PlaybookVersionModel.playbook_id == playbook_id.value)
        )
        listings = [
            VersionListing(
                id=version.id,
                short_id=version.short_id,
                version_number=version.version_number,
                targets=tuple(version.targets),
                step_count=step_count,
                pullable=pullable,
                revoked_at=version.revoked_at,
                restored_from_version_id=version.restored_from_version_id,
                created_at=version.created_at,
            )
            for version, step_count, pullable in rows.all()
        ]
        return listings, total or 0

    async def _with_steps(self, model: PlaybookVersionModel) -> PlaybookVersion:
        steps = (
            await self._session.scalars(
                select(PlaybookVersionStepModel).where(
                    PlaybookVersionStepModel.version_id == model.id
                )
            )
        ).all()
        return version_to_domain(model, steps)
