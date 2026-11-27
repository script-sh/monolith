from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete, exists, func, select, update

from src.app.domain.playbooks.projections import PlaybookListing, VersionListing
from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
from src.app.domain.playbooks.value_objects.os_target import Visibility
from src.app.infrastructure.persistence.sqlalchemy.mappers.playbook_mapper import (
    playbook_to_domain,
    playbook_to_model,
    version_steps_to_models,
    version_to_model,
)
from src.app.infrastructure.persistence.sqlalchemy.models.compiled_script_model import (
    CompiledScriptModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.insight_models import PlaybookTagModel
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from src.app.domain.playbooks.entities.playbook import Playbook
    from src.app.domain.playbooks.entities.playbook_version import PlaybookVersion
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookFilter
    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId
    from src.app.domain.playbooks.value_objects.playbook_title import PlaybookTitle
    from src.app.domain.playbooks.value_objects.short_id import ShortId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.value_objects import WorkspaceId


def _escape_like(literal: str) -> str:
    return literal.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _matching_in(workspace_id: WorkspaceId, matching: PlaybookFilter) -> list[ColumnElement[bool]]:
    """Shared by the page and its total, so the two cannot disagree about what matched."""
    scope = [
        PlaybookModel.workspace_id == workspace_id.value,
        PlaybookModel.deleted_at.is_(None),
    ]
    if matching.title_contains is not None:
        scope.append(
            PlaybookModel.title.ilike(f"%{_escape_like(matching.title_contains)}%", escape="\\")
        )
    if matching.tag is not None:
        scope.append(
            exists().where(
                PlaybookTagModel.playbook_id == PlaybookModel.id,
                PlaybookTagModel.tag == matching.tag,
            )
        )
    return scope


class SqlAlchemyPlaybookRepository(PlaybookRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, playbook: Playbook, version: PlaybookVersion) -> None:
        """The insert order is the whole point of this method existing.

        `playbooks.current_version_id` is NOT NULL and points at a version row that does not
        exist yet; the foreign key is deferred to COMMIT, which is what makes that legal. The
        version's own key back to the playbook is not deferred, so the playbook must go
        first. Flushing between the two keeps that order explicit rather than leaving it to
        the unit of work's ordering.
        """
        self._session.add(playbook_to_model(playbook))
        await self._session.flush()
        self._session.add(version_to_model(version))
        await self._session.flush()
        for step in version_steps_to_models(version):
            self._session.add(step)
        await self._session.flush()

    async def get(self, playbook_id: PlaybookId) -> Playbook | None:
        model = await self._session.scalar(
            select(PlaybookModel).where(
                PlaybookModel.id == playbook_id.value,
                PlaybookModel.deleted_at.is_(None),
            )
        )
        return playbook_to_domain(model) if model else None

    async def short_id_taken(self, short_id: ShortId) -> bool:
        taken = await self._session.scalar(
            select(
                exists().where(PlaybookModel.short_id == short_id.value)
                | exists().where(PlaybookVersionModel.short_id == short_id.value)
            )
        )
        return bool(taken)

    async def lock(self, playbook_id: PlaybookId) -> Playbook | None:
        """Under READ COMMITTED this re-reads the row once the lock is granted, so a waiter
        sees the winner's committed result rather than the snapshot it started with. That is
        what makes the unchanged-version comparison free of a window between reading and
        deciding, and what stops a mint from slipping past a concurrent soft-delete."""
        model = await self._session.scalar(
            select(PlaybookModel)
            .where(
                PlaybookModel.id == playbook_id.value,
                PlaybookModel.deleted_at.is_(None),
            )
            .with_for_update()
        )
        return playbook_to_domain(model) if model else None

    async def list_in(
        self, workspace_id: WorkspaceId, limit: int, offset: int, matching: PlaybookFilter
    ) -> tuple[list[PlaybookListing], int]:
        """One query for the page, joining the current version and counting its steps in a
        grouped subquery - never a query per row."""
        scope = _matching_in(workspace_id, matching)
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
                PlaybookModel,
                PlaybookVersionModel,
                func.coalesce(step_counts.c.step_count, 0),
                CompiledScriptModel.version_id.is_not(None),
            )
            .join(
                PlaybookVersionModel,
                PlaybookModel.current_version_id == PlaybookVersionModel.id,
            )
            .outerjoin(step_counts, step_counts.c.version_id == PlaybookVersionModel.id)
            .outerjoin(
                CompiledScriptModel,
                CompiledScriptModel.version_id == PlaybookVersionModel.id,
            )
            .where(*scope)
            .order_by(PlaybookModel.updated_at.desc(), PlaybookModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        total = await self._session.scalar(
            select(func.count()).select_from(PlaybookModel).where(*scope)
        )
        listings = [
            PlaybookListing(
                id=playbook.id,
                short_id=playbook.short_id,
                workspace_id=playbook.workspace_id,
                title=playbook.title,
                default_targets=tuple(playbook.targets),
                visibility=playbook.visibility,
                latest_link_enabled=playbook.latest_link_enabled,
                current_version=VersionListing(
                    id=version.id,
                    short_id=version.short_id,
                    version_number=version.version_number,
                    targets=tuple(version.targets),
                    step_count=step_count,
                    pullable=pullable,
                    revoked_at=version.revoked_at,
                    restored_from_version_id=version.restored_from_version_id,
                    created_at=version.created_at,
                ),
                created_at=playbook.created_at,
                updated_at=playbook.updated_at,
            )
            for playbook, version, step_count, pullable in rows.all()
        ]
        return listings, total or 0

    async def set_access(
        self,
        playbook_id: PlaybookId,
        *,
        visibility: Visibility | None,
        latest_link_enabled: bool | None,
        at: datetime,
    ) -> None:
        values: dict[str, object] = {"updated_at": at}
        if visibility is not None:
            values["visibility"] = visibility.value
        if latest_link_enabled is not None:
            values["latest_link_enabled"] = latest_link_enabled
        await self._session.execute(
            update(PlaybookModel).where(PlaybookModel.id == playbook_id.value).values(**values)
        )

    async def move(self, playbook_id: PlaybookId, workspace_id: WorkspaceId, at: datetime) -> None:
        await self._session.execute(
            update(PlaybookModel)
            .where(PlaybookModel.id == playbook_id.value)
            .values(workspace_id=workspace_id.value, updated_at=at)
        )

    async def rename(self, playbook_id: PlaybookId, title: PlaybookTitle, at: datetime) -> None:
        await self._session.execute(
            update(PlaybookModel)
            .where(PlaybookModel.id == playbook_id.value)
            .values(title=title.value, updated_at=at)
        )

    async def update(self, playbook: Playbook) -> None:
        """Deliberately does not write visibility: nothing in this slice changes it, and a
        blanket UPDATE would let a stale in-memory value overwrite the column."""
        await self._session.execute(
            update(PlaybookModel)
            .where(PlaybookModel.id == playbook.id.value)
            .values(
                title=playbook.title.value,
                os_target=None if playbook.os_target is None else playbook.os_target.value,
                targets=[target.value for target in playbook.targets.values],
                context=playbook.context.to_json(),
                current_version_id=playbook.current_version_id.value,
                updated_at=playbook.updated_at,
                deleted_at=playbook.deleted_at,
            )
        )

    async def revoke_all_versions(self, playbook_id: PlaybookId, at: datetime) -> int:
        """Conditional rather than blanket, so a version already revoked keeps the timestamp
        that records when its link actually died."""
        revoked = await self._session.execute(
            update(PlaybookVersionModel)
            .where(
                PlaybookVersionModel.playbook_id == playbook_id.value,
                PlaybookVersionModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(PlaybookVersionModel.id)
        )
        return len(revoked.scalars().all())

    async def move_non_private(self, from_workspace: WorkspaceId, to_workspace: WorkspaceId) -> int:
        """The COMPLEMENT of private, never an equality on public.

        Stated this way, this method and the one below partition every row in the workspace
        for any value the column can hold - not only the two the CHECK constraint admits. The
        complement sits here rather than on the deletion side because an unrecognised value
        is not evidence that a row is private, so if the constraint were ever dropped a stray
        value would be preserved on the ghost rather than destroyed.

        Soft-deleted playbooks are included on purpose: the workspace is going, so every row
        has to be settled one way or the other or deleting it fails on the foreign key.
        """
        moved = await self._session.execute(
            update(PlaybookModel)
            .where(
                PlaybookModel.workspace_id == from_workspace.value,
                PlaybookModel.visibility != Visibility.PRIVATE.value,
            )
            .values(workspace_id=to_workspace.value)
            .returning(PlaybookModel.id)
        )
        return len(moved.scalars().all())

    async def delete_private_in(self, workspace_id: WorkspaceId) -> int:
        """An exact match, because this one destroys data and destruction must require a
        positive determination. Versions and assembly rows cascade; CAS steps do not, since
        they are global and hold no personal data."""
        deleted = await self._session.execute(
            delete(PlaybookModel)
            .where(
                PlaybookModel.workspace_id == workspace_id.value,
                PlaybookModel.visibility == Visibility.PRIVATE.value,
            )
            .returning(PlaybookModel.id)
        )
        return len(deleted.scalars().all())

    async def reassign_author(self, from_user: UserId, to_user: UserId) -> int:
        reassigned = await self._session.execute(
            update(PlaybookModel)
            .where(PlaybookModel.user_id == from_user.value)
            .values(user_id=to_user.value)
            .returning(PlaybookModel.id)
        )
        return len(reassigned.scalars().all())
