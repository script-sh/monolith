from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from src.app.domain.playbooks.repositories.approval_repository import (
    Approval,
    ApprovalRepository,
    ApprovalState,
    PendingVersion,
)
from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookModel,
    PlaybookVersionModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    VersionApprovalModel,
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession


class SqlAlchemyApprovalRepository(ApprovalRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, version_id: VersionId) -> Approval | None:
        requester = aliased(UserModel)
        decider = aliased(UserModel)
        row = (
            await self._session.execute(
                select(VersionApprovalModel, requester.username, decider.username)
                .outerjoin(requester, requester.id == VersionApprovalModel.requested_by)
                .outerjoin(decider, decider.id == VersionApprovalModel.decided_by)
                .where(VersionApprovalModel.version_id == version_id.value)
            )
        ).one_or_none()
        if row is None:
            return None
        model, requested_by, decided_by = row
        return Approval(
            state=ApprovalState(model.state),
            requested_by=None if model.requested_by is None else UserId(model.requested_by),
            requested_by_name=requested_by,
            requested_at=model.requested_at,
            decided_by_name=decided_by,
            decided_at=model.decided_at,
            reason=model.reason,
        )

    async def request(self, version_id: VersionId, by: UserId, at: datetime) -> None:
        values = {
            "state": ApprovalState.PENDING.value,
            "requested_by": by.value,
            "requested_at": at,
            "decided_by": None,
            "decided_at": None,
            "reason": None,
        }
        await self._session.execute(
            insert(VersionApprovalModel)
            .values(version_id=version_id.value, **values)
            .on_conflict_do_update(index_elements=[VersionApprovalModel.version_id], set_=values)
        )

    async def decide(
        self,
        version_id: VersionId,
        state: ApprovalState,
        by: UserId,
        at: datetime,
        reason: str | None,
    ) -> bool:
        decided = await self._session.execute(
            update(VersionApprovalModel)
            .where(
                VersionApprovalModel.version_id == version_id.value,
                VersionApprovalModel.state == ApprovalState.PENDING.value,
            )
            .values(state=state.value, decided_by=by.value, decided_at=at, reason=reason)
            .returning(VersionApprovalModel.version_id)
        )
        return decided.scalar_one_or_none() is not None

    async def approve_pending(
        self,
        *,
        workspace_id: WorkspaceId | None = None,
        playbook_id: PlaybookId | None = None,
        by: UserId | None,
        at: datetime,
        reason: str,
    ) -> list[VersionId]:
        versions = select(PlaybookVersionModel.id).join(
            PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id
        )
        if workspace_id is not None and playbook_id is None:
            versions = versions.where(
                PlaybookModel.workspace_id == workspace_id.value, PlaybookModel.deleted_at.is_(None)
            )
        elif playbook_id is not None and workspace_id is None:
            versions = versions.where(PlaybookModel.id == playbook_id.value)
        else:
            raise ValueError("approve the pending rows of a workspace or of a playbook")
        approved = await self._session.execute(
            update(VersionApprovalModel)
            .where(
                VersionApprovalModel.state == ApprovalState.PENDING.value,
                VersionApprovalModel.version_id.in_(versions),
            )
            .values(
                state=ApprovalState.APPROVED.value,
                decided_by=None if by is None else by.value,
                decided_at=at,
                reason=reason,
            )
            .returning(VersionApprovalModel.version_id)
            .execution_options(synchronize_session=False)
        )
        return [VersionId(row) for row in sorted(approved.scalars())]

    async def waiting_without_four_eyes(self) -> list[WorkspaceId]:
        four_eyes = select(WorkspacePolicyModel.workspace_id).where(
            WorkspacePolicyModel.four_eyes.is_(True)
        )
        found = await self._session.scalars(
            select(PlaybookModel.workspace_id)
            .distinct()
            .join(PlaybookVersionModel, PlaybookVersionModel.playbook_id == PlaybookModel.id)
            .join(
                VersionApprovalModel,
                VersionApprovalModel.version_id == PlaybookVersionModel.id,
            )
            .where(
                VersionApprovalModel.state == ApprovalState.PENDING.value,
                PlaybookModel.deleted_at.is_(None),
                PlaybookModel.workspace_id.not_in(four_eyes),
            )
            .order_by(PlaybookModel.workspace_id)
        )
        return [WorkspaceId(workspace_id) for workspace_id in found]

    async def latest_servable(
        self, playbook_id: PlaybookId, *, four_eyes: bool
    ) -> VersionId | None:
        blocking = [ApprovalState.REJECTED.value]
        if four_eyes:
            blocking.append(ApprovalState.PENDING.value)
        found = await self._session.scalar(
            select(PlaybookVersionModel.id)
            .outerjoin(
                VersionApprovalModel, VersionApprovalModel.version_id == PlaybookVersionModel.id
            )
            .where(
                PlaybookVersionModel.playbook_id == playbook_id.value,
                or_(
                    VersionApprovalModel.state.is_(None),
                    VersionApprovalModel.state.not_in(blocking),
                ),
            )
            .order_by(PlaybookVersionModel.version_number.desc())
            .limit(1)
        )
        return None if found is None else VersionId(found)

    async def pending_in(self, workspace_id: WorkspaceId) -> list[PendingVersion]:
        rows = await self._session.execute(
            select(
                VersionApprovalModel,
                PlaybookVersionModel.version_number,
                PlaybookModel.id,
                PlaybookModel.title,
                UserModel.username,
            )
            .join(PlaybookVersionModel, PlaybookVersionModel.id == VersionApprovalModel.version_id)
            .join(PlaybookModel, PlaybookModel.id == PlaybookVersionModel.playbook_id)
            .outerjoin(UserModel, UserModel.id == VersionApprovalModel.requested_by)
            .where(
                PlaybookModel.workspace_id == workspace_id.value,
                PlaybookModel.deleted_at.is_(None),
                VersionApprovalModel.state == ApprovalState.PENDING.value,
            )
            .order_by(VersionApprovalModel.requested_at)
        )
        return [
            PendingVersion(
                version_id=VersionId(model.version_id),
                playbook_id=PlaybookId(playbook_id),
                playbook_title=title,
                version_number=number,
                requested_by=username,
                requested_at=model.requested_at,
            )
            for model, number, playbook_id, title, username in rows.tuples()
        ]
