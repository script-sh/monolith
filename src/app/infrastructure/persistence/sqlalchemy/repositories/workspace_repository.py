from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import case, delete, func, literal, select, union_all, update

from src.app.domain.ai.chat_models import platform_entry
from src.app.domain.fleet.alerts import default_rules
from src.app.domain.operators.operator import new_assistant
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.activity import Action
from src.app.domain.workspaces.entities import Invitation, Workspace
from src.app.domain.workspaces.organizations import OrganizationId, OrgRole
from src.app.domain.workspaces.repositories import (
    InvitationRepository,
    MemberListing,
    OpenInvitation,
    PrincipalRoles,
    WorkspaceListing,
    WorkspaceRepository,
)
from src.app.domain.workspaces.value_objects import (
    Role,
    WorkspaceId,
    WorkspaceKind,
    WorkspaceName,
)
from src.app.infrastructure.persistence.sqlalchemy.models.organization_model import (
    OrganizationMemberModel,
    OrganizationModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import (
    WorkspaceInvitationModel,
    WorkspaceMemberModel,
    WorkspaceModel,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_chat_model_repository import (
    SqlAlchemyChatModelRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.alert_store import (
    SqlAlchemyAlertStore,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.operator_repository import (
    SqlAlchemyOperatorRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.policy_repository import (
    SqlAlchemyActivityLog,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.domain.workspaces.entities import Membership


def _to_domain(model: WorkspaceModel) -> Workspace:
    return Workspace(
        id=WorkspaceId(model.id),
        kind=WorkspaceKind(model.kind),
        name=WorkspaceName(model.name),
        personal_owner_id=(
            None if model.personal_owner_id is None else UserId(model.personal_owner_id)
        ),
        created_at=model.created_at,
        deleted_at=model.deleted_at,
        organization_id=(
            None if model.organization_id is None else OrganizationId(model.organization_id)
        ),
    )


def _invitation_to_domain(model: WorkspaceInvitationModel) -> Invitation:
    return Invitation(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        email=model.email,
        role=Role(model.role),
        token_hash=model.token_hash,
        invited_by=None if model.invited_by is None else UserId(model.invited_by),
        created_at=model.created_at,
        expires_at=model.expires_at,
        accepted_at=model.accepted_at,
        revoked_at=model.revoked_at,
    )


_ROLE_ORDER = case(
    (WorkspaceMemberModel.role == Role.OWNER.value, 0),
    (WorkspaceMemberModel.role == Role.ADMIN.value, 1),
    (WorkspaceMemberModel.role == Role.EDITOR.value, 2),
    else_=3,
)


class SqlAlchemyWorkspaceRepository(WorkspaceRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, workspace: Workspace, owner: Membership) -> None:
        self._session.add(
            WorkspaceModel(
                id=workspace.id.value,
                kind=workspace.kind.value,
                name=workspace.name.value,
                personal_owner_id=(
                    None
                    if workspace.personal_owner_id is None
                    else workspace.personal_owner_id.value
                ),
                created_at=workspace.created_at,
                deleted_at=workspace.deleted_at,
                organization_id=(
                    None if workspace.organization_id is None else workspace.organization_id.value
                ),
            )
        )
        await self._session.flush()
        await self.add_member(owner)
        assistant = new_assistant(workspace.id, workspace.created_at)
        await SqlAlchemyOperatorRepository(self._session).add(assistant)
        alerts = SqlAlchemyAlertStore(self._session)
        for rule in default_rules(workspace.id):
            await alerts.add(rule)
        await SqlAlchemyChatModelRepository(self._session).add(
            platform_entry(workspace.id, workspace.created_at, is_default=True)
        )
        await SqlAlchemyActivityLog(self._session).record(
            workspace.id,
            None,
            Action.ASSISTANT_CREATED,
            {"operator_id": str(assistant.id)},
            workspace.created_at,
        )

    async def get(self, workspace_id: WorkspaceId) -> Workspace | None:
        model = await self._session.scalar(
            select(WorkspaceModel).where(
                WorkspaceModel.id == workspace_id.value, WorkspaceModel.deleted_at.is_(None)
            )
        )
        return None if model is None else _to_domain(model)

    async def get_deleted(self, workspace_id: WorkspaceId) -> Workspace | None:
        model = await self._session.scalar(
            select(WorkspaceModel).where(
                WorkspaceModel.id == workspace_id.value, WorkspaceModel.deleted_at.is_not(None)
            )
        )
        return None if model is None else _to_domain(model)

    async def lock(
        self, workspace_id: WorkspaceId, *, include_deleted: bool = False
    ) -> Workspace | None:
        statement = (
            select(WorkspaceModel).where(WorkspaceModel.id == workspace_id.value).with_for_update()
        )
        if not include_deleted:
            statement = statement.where(WorkspaceModel.deleted_at.is_(None))
        model = await self._session.scalar(statement)
        return None if model is None else _to_domain(model)

    async def personal_of(self, user_id: UserId) -> Workspace | None:
        model = await self._session.scalar(
            select(WorkspaceModel).where(WorkspaceModel.personal_owner_id == user_id.value)
        )
        return None if model is None else _to_domain(model)

    async def list_for(self, user_id: UserId) -> list[WorkspaceListing]:
        member_counts = (
            select(
                WorkspaceMemberModel.workspace_id.label("workspace_id"),
                func.count().label("members"),
            )
            .group_by(WorkspaceMemberModel.workspace_id)
            .subquery()
        )
        group = case(
            (WorkspaceModel.kind == WorkspaceKind.PERSONAL.value, 0),
            (WorkspaceModel.organization_id.is_(None), 1),
            else_=2,
        )
        rows = await self._session.execute(
            select(
                WorkspaceModel,
                WorkspaceMemberModel.role,
                member_counts.c.members,
                OrganizationModel.name,
                OrganizationMemberModel.role,
            )
            .join(WorkspaceMemberModel, WorkspaceMemberModel.workspace_id == WorkspaceModel.id)
            .join(member_counts, member_counts.c.workspace_id == WorkspaceModel.id)
            .outerjoin(OrganizationModel, OrganizationModel.id == WorkspaceModel.organization_id)
            .outerjoin(
                OrganizationMemberModel,
                (OrganizationMemberModel.organization_id == WorkspaceModel.organization_id)
                & (OrganizationMemberModel.user_id == user_id.value),
            )
            .where(
                WorkspaceMemberModel.user_id == user_id.value,
                WorkspaceModel.deleted_at.is_(None),
            )
            .order_by(
                group,
                func.lower(func.coalesce(OrganizationModel.name, "")),
                WorkspaceModel.organization_id,
                func.lower(WorkspaceModel.name),
                WorkspaceModel.id,
            )
        )
        return [
            WorkspaceListing(
                workspace=_to_domain(model),
                role=Role(role),
                member_count=members,
                organization_name=organization_name,
                organization_role=None if org_role is None else OrgRole(org_role),
            )
            for model, role, members, organization_name, org_role in rows.all()
        ]

    async def count_owned_standalone_teams(self, user_id: UserId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceMemberModel)
            .join(WorkspaceModel, WorkspaceModel.id == WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceMemberModel.user_id == user_id.value,
                WorkspaceMemberModel.role == Role.OWNER.value,
                WorkspaceModel.kind == WorkspaceKind.TEAM.value,
                WorkspaceModel.organization_id.is_(None),
                WorkspaceModel.deleted_at.is_(None),
            )
        )
        return counted or 0

    async def set_name(self, workspace_id: WorkspaceId, name: str) -> None:
        await self._session.execute(
            update(WorkspaceModel).where(WorkspaceModel.id == workspace_id.value).values(name=name)
        )

    async def set_deleted(self, workspace_id: WorkspaceId, at: datetime | None) -> None:
        await self._session.execute(
            update(WorkspaceModel)
            .where(WorkspaceModel.id == workspace_id.value)
            .values(deleted_at=at)
        )

    async def set_organization(
        self, workspace_id: WorkspaceId, organization_id: OrganizationId | None
    ) -> None:
        await self._session.execute(
            update(WorkspaceModel)
            .where(WorkspaceModel.id == workspace_id.value)
            .values(organization_id=None if organization_id is None else organization_id.value)
        )

    async def roles_of(self, user_id: UserId) -> PrincipalRoles:
        """One statement for both kinds of role, so loading a principal stays at two."""
        teams = (
            select(
                literal("w").label("scope"),
                WorkspaceMemberModel.workspace_id.label("id"),
                WorkspaceMemberModel.role.label("role"),
            )
            .join(WorkspaceModel, WorkspaceModel.id == WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceMemberModel.user_id == user_id.value,
                WorkspaceModel.deleted_at.is_(None),
            )
        )
        organizations = (
            select(
                literal("o").label("scope"),
                OrganizationMemberModel.organization_id.label("id"),
                OrganizationMemberModel.role.label("role"),
            )
            .join(
                OrganizationModel, OrganizationModel.id == OrganizationMemberModel.organization_id
            )
            .where(
                OrganizationMemberModel.user_id == user_id.value,
                OrganizationModel.deleted_at.is_(None),
            )
        )
        rows = await self._session.execute(union_all(teams, organizations))
        workspaces: dict[WorkspaceId, Role] = {}
        orgs: dict[OrganizationId, OrgRole] = {}
        for scope, identifier, role in rows.all():
            if scope == "w":
                workspaces[WorkspaceId(identifier)] = Role(role)
            else:
                orgs[OrganizationId(identifier)] = OrgRole(role)
        return PrincipalRoles(workspaces=workspaces, organizations=orgs)

    async def role_of(
        self, workspace_id: WorkspaceId, user_id: UserId, *, include_deleted: bool = False
    ) -> Role | None:
        statement = (
            select(WorkspaceMemberModel.role)
            .join(WorkspaceModel, WorkspaceModel.id == WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceMemberModel.workspace_id == workspace_id.value,
                WorkspaceMemberModel.user_id == user_id.value,
            )
        )
        if not include_deleted:
            statement = statement.where(WorkspaceModel.deleted_at.is_(None))
        role = await self._session.scalar(statement)
        return None if role is None else Role(role)

    async def members(self, workspace_id: WorkspaceId) -> list[MemberListing]:
        rows = await self._session.execute(
            select(
                WorkspaceMemberModel.user_id,
                UserModel.username,
                UserModel.email,
                WorkspaceMemberModel.role,
                WorkspaceMemberModel.created_at,
            )
            .join(UserModel, UserModel.id == WorkspaceMemberModel.user_id)
            .where(WorkspaceMemberModel.workspace_id == workspace_id.value)
            .order_by(_ROLE_ORDER, WorkspaceMemberModel.created_at, WorkspaceMemberModel.user_id)
        )
        return [
            MemberListing(
                user_id=UserId(user_id),
                username=username,
                email=email,
                role=Role(role),
                joined_at=joined_at,
            )
            for user_id, username, email, role, joined_at in rows.all()
        ]

    async def add_member(self, membership: Membership) -> None:
        self._session.add(
            WorkspaceMemberModel(
                workspace_id=membership.workspace_id.value,
                user_id=membership.user_id.value,
                role=membership.role.value,
                created_at=membership.created_at,
            )
        )
        await self._session.flush()

    async def set_role(self, workspace_id: WorkspaceId, user_id: UserId, role: Role) -> None:
        await self._session.execute(
            update(WorkspaceMemberModel)
            .where(
                WorkspaceMemberModel.workspace_id == workspace_id.value,
                WorkspaceMemberModel.user_id == user_id.value,
            )
            .values(role=role.value)
        )

    async def remove_member(self, workspace_id: WorkspaceId, user_id: UserId) -> None:
        await self._session.execute(
            delete(WorkspaceMemberModel).where(
                WorkspaceMemberModel.workspace_id == workspace_id.value,
                WorkspaceMemberModel.user_id == user_id.value,
            )
        )

    async def count_members(self, workspace_id: WorkspaceId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceMemberModel)
            .where(WorkspaceMemberModel.workspace_id == workspace_id.value)
        )
        return counted or 0

    async def count_owners(self, workspace_id: WorkspaceId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceMemberModel)
            .where(
                WorkspaceMemberModel.workspace_id == workspace_id.value,
                WorkspaceMemberModel.role == Role.OWNER.value,
            )
        )
        return counted or 0

    async def has_member_with_email(self, workspace_id: WorkspaceId, email: str) -> bool:
        found = await self._session.scalar(
            select(WorkspaceMemberModel.user_id)
            .join(UserModel, UserModel.id == WorkspaceMemberModel.user_id)
            .where(
                WorkspaceMemberModel.workspace_id == workspace_id.value,
                UserModel.email == email,
            )
        )
        return found is not None

    async def standalone_teams_of_owner(
        self, user_id: UserId
    ) -> list[tuple[WorkspaceId, int, int]]:
        owners = func.count().filter(WorkspaceMemberModel.role == Role.OWNER.value)
        mine = (
            select(WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceMemberModel.user_id == user_id.value,
                WorkspaceMemberModel.role == Role.OWNER.value,
            )
            .scalar_subquery()
        )
        rows = await self._session.execute(
            select(WorkspaceMemberModel.workspace_id, owners, func.count())
            .join(WorkspaceModel, WorkspaceModel.id == WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceMemberModel.workspace_id.in_(mine),
                WorkspaceModel.kind == WorkspaceKind.TEAM.value,
                WorkspaceModel.organization_id.is_(None),
                WorkspaceModel.deleted_at.is_(None),
            )
            .group_by(WorkspaceMemberModel.workspace_id)
            .order_by(WorkspaceMemberModel.workspace_id)
        )
        return [
            (WorkspaceId(workspace_id), owner_count, member_count)
            for workspace_id, owner_count, member_count in rows.all()
        ]

    async def purgeable(self, cutoff: datetime, limit: int) -> list[WorkspaceId]:
        rows = await self._session.scalars(
            select(WorkspaceModel.id)
            .where(
                WorkspaceModel.kind == WorkspaceKind.TEAM.value,
                WorkspaceModel.deleted_at < cutoff,
            )
            .order_by(WorkspaceModel.deleted_at)
            .limit(limit)
        )
        return [WorkspaceId(workspace_id) for workspace_id in rows.all()]

    async def hard_delete(self, workspace_id: WorkspaceId) -> None:
        await self._session.execute(
            delete(WorkspaceModel).where(WorkspaceModel.id == workspace_id.value)
        )


class SqlAlchemyInvitationRepository(InvitationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, invitation: Invitation) -> Invitation:
        model = WorkspaceInvitationModel(
            workspace_id=invitation.workspace_id.value,
            email=invitation.email,
            role=invitation.role.value,
            token_hash=invitation.token_hash,
            invited_by=None if invitation.invited_by is None else invitation.invited_by.value,
            created_at=invitation.created_at,
            expires_at=invitation.expires_at,
        )
        self._session.add(model)
        await self._session.flush()
        return _invitation_to_domain(model)

    async def pending(self, workspace_id: WorkspaceId, now: datetime) -> list[Invitation]:
        rows = await self._session.scalars(
            select(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.workspace_id == workspace_id.value,
                WorkspaceInvitationModel.accepted_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
                WorkspaceInvitationModel.expires_at > now,
            )
            .order_by(WorkspaceInvitationModel.created_at.desc(), WorkspaceInvitationModel.id)
        )
        return [_invitation_to_domain(model) for model in rows.all()]

    async def count_pending(self, workspace_id: WorkspaceId, now: datetime) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.workspace_id == workspace_id.value,
                WorkspaceInvitationModel.accepted_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
                WorkspaceInvitationModel.expires_at > now,
            )
        )
        return counted or 0

    async def revoke(self, workspace_id: WorkspaceId, invitation_id: int, at: datetime) -> bool:
        revoked = await self._session.execute(
            update(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.id == invitation_id,
                WorkspaceInvitationModel.workspace_id == workspace_id.value,
                WorkspaceInvitationModel.accepted_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(WorkspaceInvitationModel.id)
        )
        return revoked.scalar_one_or_none() is not None

    async def revoke_for_email(self, workspace_id: WorkspaceId, email: str, at: datetime) -> None:
        """Expired ones too: the partial unique index counts every row not accepted or revoked,
        whatever its expiry."""
        await self._session.execute(
            update(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.workspace_id == workspace_id.value,
                WorkspaceInvitationModel.email == email,
                WorkspaceInvitationModel.accepted_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
        )

    async def find_open(self, token_hash: str, now: datetime) -> OpenInvitation | None:
        row = (
            await self._session.execute(
                select(WorkspaceInvitationModel, WorkspaceModel.name, UserModel.username)
                .join(WorkspaceModel, WorkspaceModel.id == WorkspaceInvitationModel.workspace_id)
                .outerjoin(UserModel, UserModel.id == WorkspaceInvitationModel.invited_by)
                .where(
                    WorkspaceInvitationModel.token_hash == token_hash,
                    WorkspaceInvitationModel.accepted_at.is_(None),
                    WorkspaceInvitationModel.revoked_at.is_(None),
                    WorkspaceInvitationModel.expires_at > now,
                    WorkspaceModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if row is None:
            return None
        model, workspace_name, inviter = row
        return OpenInvitation(
            invitation=_invitation_to_domain(model),
            workspace_name=workspace_name,
            invited_by=inviter,
        )

    async def mark_accepted(self, invitation_id: int, at: datetime) -> bool:
        accepted = await self._session.execute(
            update(WorkspaceInvitationModel)
            .where(
                WorkspaceInvitationModel.id == invitation_id,
                WorkspaceInvitationModel.accepted_at.is_(None),
                WorkspaceInvitationModel.revoked_at.is_(None),
            )
            .values(accepted_at=at)
            .returning(WorkspaceInvitationModel.id)
        )
        return accepted.scalar_one_or_none() is not None
