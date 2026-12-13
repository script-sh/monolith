from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import case, delete, exists, func, select, text, update

from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.organizations import (
    OpenOrgInvitation,
    OrgAction,
    Organization,
    OrganizationActivityLog,
    OrganizationId,
    OrganizationListing,
    OrganizationRepository,
    OrgInvitation,
    OrgInvitationRepository,
    OrgMemberListing,
    OrgMembership,
    OrgRole,
    TeamSummary,
)
from src.app.domain.workspaces.value_objects import (
    Role,
    WorkspaceId,
    WorkspaceKind,
    WorkspaceName,
)
from src.app.infrastructure.persistence.sqlalchemy.models.ai_model import AiUsageModel
from src.app.infrastructure.persistence.sqlalchemy.models.fleet_model import MachineModel
from src.app.infrastructure.persistence.sqlalchemy.models.organization_model import (
    OrganizationEventModel,
    OrganizationInvitationModel,
    OrganizationMemberModel,
    OrganizationModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.models.workspace_model import (
    WorkspaceMemberModel,
    WorkspaceModel,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.ai_spend import MONTH_START
from src.app.infrastructure.persistence.sqlalchemy.repositories.workspace_repository import (
    _to_domain as _workspace,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

_ROLE_ORDER = case(
    (OrganizationMemberModel.role == OrgRole.OWNER.value, 0),
    (OrganizationMemberModel.role == OrgRole.ADMIN.value, 1),
    else_=2,
)


def _invitation_to_domain(model: OrganizationInvitationModel) -> OrgInvitation:
    return OrgInvitation(
        id=model.id,
        organization_id=OrganizationId(model.organization_id),
        email=model.email,
        role=OrgRole(model.role),
        team_id=None if model.team_id is None else WorkspaceId(model.team_id),
        team_role=None if model.team_role is None else Role(model.team_role),
        token_hash=model.token_hash,
        invited_by=None if model.invited_by is None else UserId(model.invited_by),
        created_at=model.created_at,
        expires_at=model.expires_at,
        accepted_at=model.accepted_at,
        revoked_at=model.revoked_at,
    )


def _to_domain(model: OrganizationModel) -> Organization:
    return Organization(
        id=OrganizationId(model.id),
        name=WorkspaceName(model.name),
        created_at=model.created_at,
        deleted_at=model.deleted_at,
    )


class SqlAlchemyOrganizationRepository(OrganizationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, organization: Organization, owner: OrgMembership) -> None:
        self._session.add(
            OrganizationModel(
                id=organization.id.value,
                name=organization.name.value,
                created_at=organization.created_at,
                deleted_at=organization.deleted_at,
            )
        )
        await self._session.flush()
        await self.add_member_if_absent(owner)

    async def get(self, organization_id: OrganizationId) -> Organization | None:
        model = await self._session.scalar(
            select(OrganizationModel).where(
                OrganizationModel.id == organization_id.value,
                OrganizationModel.deleted_at.is_(None),
            )
        )
        return None if model is None else _to_domain(model)

    async def get_deleted(self, organization_id: OrganizationId) -> Organization | None:
        model = await self._session.scalar(
            select(OrganizationModel).where(
                OrganizationModel.id == organization_id.value,
                OrganizationModel.deleted_at.is_not(None),
            )
        )
        return None if model is None else _to_domain(model)

    async def lock(
        self, organization_id: OrganizationId, *, include_deleted: bool = False
    ) -> Organization | None:
        statement = (
            select(OrganizationModel)
            .where(OrganizationModel.id == organization_id.value)
            .with_for_update()
        )
        if not include_deleted:
            statement = statement.where(OrganizationModel.deleted_at.is_(None))
        model = await self._session.scalar(statement)
        return None if model is None else _to_domain(model)

    async def list_for(self, user_id: UserId) -> list[OrganizationListing]:
        members = (
            select(
                OrganizationMemberModel.organization_id.label("organization_id"),
                func.count().label("members"),
            )
            .group_by(OrganizationMemberModel.organization_id)
            .subquery()
        )
        teams = (
            select(
                WorkspaceModel.organization_id.label("organization_id"),
                func.count().label("teams"),
            )
            .where(WorkspaceModel.organization_id.is_not(None), WorkspaceModel.deleted_at.is_(None))
            .group_by(WorkspaceModel.organization_id)
            .subquery()
        )
        rows = await self._session.execute(
            select(
                OrganizationModel,
                OrganizationMemberModel.role,
                members.c.members,
                func.coalesce(teams.c.teams, 0),
            )
            .join(
                OrganizationMemberModel,
                OrganizationMemberModel.organization_id == OrganizationModel.id,
            )
            .join(members, members.c.organization_id == OrganizationModel.id)
            .outerjoin(teams, teams.c.organization_id == OrganizationModel.id)
            .where(
                OrganizationMemberModel.user_id == user_id.value,
                OrganizationModel.deleted_at.is_(None),
            )
            .order_by(func.lower(OrganizationModel.name), OrganizationModel.id)
        )
        return [
            OrganizationListing(
                organization=_to_domain(model),
                role=OrgRole(role),
                member_count=member_count,
                team_count=team_count,
            )
            for model, role, member_count, team_count in rows.all()
        ]

    async def role_of(
        self, organization_id: OrganizationId, user_id: UserId, *, include_deleted: bool = False
    ) -> OrgRole | None:
        statement = (
            select(OrganizationMemberModel.role)
            .join(
                OrganizationModel, OrganizationModel.id == OrganizationMemberModel.organization_id
            )
            .where(
                OrganizationMemberModel.organization_id == organization_id.value,
                OrganizationMemberModel.user_id == user_id.value,
            )
        )
        if not include_deleted:
            statement = statement.where(OrganizationModel.deleted_at.is_(None))
        role = await self._session.scalar(statement)
        return None if role is None else OrgRole(role)

    async def members(self, organization_id: OrganizationId) -> list[OrgMemberListing]:
        rows = (
            await self._session.execute(
                select(
                    OrganizationMemberModel.user_id,
                    UserModel.username,
                    UserModel.email,
                    OrganizationMemberModel.role,
                    OrganizationMemberModel.created_at,
                )
                .join(UserModel, UserModel.id == OrganizationMemberModel.user_id)
                .where(OrganizationMemberModel.organization_id == organization_id.value)
                .order_by(
                    _ROLE_ORDER, OrganizationMemberModel.created_at, OrganizationMemberModel.user_id
                )
            )
        ).all()
        placed = await self._session.execute(
            select(WorkspaceMemberModel.user_id, WorkspaceMemberModel.workspace_id)
            .join(WorkspaceModel, WorkspaceModel.id == WorkspaceMemberModel.workspace_id)
            .where(
                WorkspaceModel.organization_id == organization_id.value,
                WorkspaceModel.deleted_at.is_(None),
            )
            .order_by(WorkspaceModel.name, WorkspaceModel.id)
        )
        teams: dict[int, list[WorkspaceId]] = {}
        for user_id, workspace_id in placed.all():
            teams.setdefault(user_id, []).append(WorkspaceId(workspace_id))
        return [
            OrgMemberListing(
                user_id=UserId(user_id),
                username=username,
                email=email,
                role=OrgRole(role),
                joined_at=joined_at,
                team_ids=teams.get(user_id, []),
            )
            for user_id, username, email, role, joined_at in rows
        ]

    async def add_member_if_absent(self, membership: OrgMembership) -> bool:
        added = await self._session.execute(
            text(
                "INSERT INTO organization_members (organization_id, user_id, role, created_at) "
                "VALUES (:organization, :user, :role, :at) ON CONFLICT DO NOTHING "
                "RETURNING user_id"
            ),
            {
                "organization": membership.organization_id.value,
                "user": membership.user_id.value,
                "role": membership.role.value,
                "at": membership.created_at,
            },
        )
        return added.scalar_one_or_none() is not None

    async def set_role(
        self, organization_id: OrganizationId, user_id: UserId, role: OrgRole
    ) -> None:
        await self._session.execute(
            update(OrganizationMemberModel)
            .where(
                OrganizationMemberModel.organization_id == organization_id.value,
                OrganizationMemberModel.user_id == user_id.value,
            )
            .values(role=role.value)
        )

    async def remove_member(
        self, organization_id: OrganizationId, user_id: UserId
    ) -> list[WorkspaceId]:
        teams = select(WorkspaceModel.id).where(
            WorkspaceModel.organization_id == organization_id.value
        )
        left = await self._session.scalars(
            delete(WorkspaceMemberModel)
            .where(
                WorkspaceMemberModel.user_id == user_id.value,
                WorkspaceMemberModel.workspace_id.in_(teams),
            )
            .returning(WorkspaceMemberModel.workspace_id)
        )
        removed = [WorkspaceId(workspace_id) for workspace_id in left.all()]
        await self._session.execute(
            delete(OrganizationMemberModel).where(
                OrganizationMemberModel.organization_id == organization_id.value,
                OrganizationMemberModel.user_id == user_id.value,
            )
        )
        return sorted(removed, key=lambda identifier: identifier.value)

    async def count_owners(self, organization_id: OrganizationId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(OrganizationMemberModel)
            .where(
                OrganizationMemberModel.organization_id == organization_id.value,
                OrganizationMemberModel.role == OrgRole.OWNER.value,
            )
        )
        return counted or 0

    async def count_members(self, organization_id: OrganizationId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(OrganizationMemberModel)
            .where(OrganizationMemberModel.organization_id == organization_id.value)
        )
        return counted or 0

    async def count_teams(self, organization_id: OrganizationId) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceModel)
            .where(
                WorkspaceModel.organization_id == organization_id.value,
                WorkspaceModel.deleted_at.is_(None),
            )
        )
        return counted or 0

    async def owned_by(self, user_id: UserId) -> list[OrganizationId]:
        rows = await self._session.scalars(
            select(OrganizationMemberModel.organization_id)
            .join(
                OrganizationModel, OrganizationModel.id == OrganizationMemberModel.organization_id
            )
            .where(
                OrganizationMemberModel.user_id == user_id.value,
                OrganizationMemberModel.role == OrgRole.OWNER.value,
                OrganizationModel.deleted_at.is_(None),
            )
            .order_by(OrganizationMemberModel.organization_id)
        )
        return [OrganizationId(identifier) for identifier in rows.all()]

    async def set_name(self, organization_id: OrganizationId, name: str) -> None:
        await self._session.execute(
            update(OrganizationModel)
            .where(OrganizationModel.id == organization_id.value)
            .values(name=name)
        )

    async def set_deleted(self, organization_id: OrganizationId, at: datetime) -> list[WorkspaceId]:
        await self._session.execute(
            update(OrganizationModel)
            .where(OrganizationModel.id == organization_id.value)
            .values(deleted_at=at)
        )
        archived = await self._session.scalars(
            update(WorkspaceModel)
            .where(
                WorkspaceModel.organization_id == organization_id.value,
                WorkspaceModel.deleted_at.is_(None),
            )
            .values(deleted_at=at)
            .returning(WorkspaceModel.id)
        )
        return sorted((WorkspaceId(identifier) for identifier in archived.all()), key=_by_value)

    async def restore(self, organization_id: OrganizationId) -> list[WorkspaceId]:
        deleted_at = await self._session.scalar(
            select(OrganizationModel.deleted_at).where(
                OrganizationModel.id == organization_id.value
            )
        )
        if deleted_at is None:
            return []
        await self._session.execute(
            update(OrganizationModel)
            .where(OrganizationModel.id == organization_id.value)
            .values(deleted_at=None)
        )
        # Exactly the teams that went with it: one archived on its own day keeps its date.
        restored = await self._session.scalars(
            update(WorkspaceModel)
            .where(
                WorkspaceModel.organization_id == organization_id.value,
                WorkspaceModel.deleted_at == deleted_at,
            )
            .values(deleted_at=None)
            .returning(WorkspaceModel.id)
        )
        return sorted((WorkspaceId(identifier) for identifier in restored.all()), key=_by_value)

    async def teams(
        self,
        organization_id: OrganizationId,
        viewer: UserId,
        *,
        workspace_id: WorkspaceId | None = None,
    ) -> list[TeamSummary]:
        member_counts = (
            select(
                WorkspaceMemberModel.workspace_id.label("workspace_id"),
                func.count().label("members"),
            )
            .group_by(WorkspaceMemberModel.workspace_id)
            .subquery()
        )
        machine_counts = (
            select(MachineModel.workspace_id.label("workspace_id"), func.count().label("machines"))
            .where(MachineModel.revoked_at.is_(None))
            .group_by(MachineModel.workspace_id)
            .subquery()
        )
        spend = (
            select(
                AiUsageModel.workspace_id.label("workspace_id"),
                func.sum(AiUsageModel.cost_usd).label("spent"),
            )
            .where(
                AiUsageModel.workspace_id.is_not(None),
                AiUsageModel.source == "workspace",
                AiUsageModel.at >= MONTH_START,
            )
            .group_by(AiUsageModel.workspace_id)
            .subquery()
        )
        statement = (
            select(
                WorkspaceModel,
                func.coalesce(member_counts.c.members, 0),
                func.coalesce(machine_counts.c.machines, 0),
                func.coalesce(spend.c.spent, 0),
                WorkspaceMemberModel.role,
            )
            .outerjoin(member_counts, member_counts.c.workspace_id == WorkspaceModel.id)
            .outerjoin(machine_counts, machine_counts.c.workspace_id == WorkspaceModel.id)
            .outerjoin(spend, spend.c.workspace_id == WorkspaceModel.id)
            .outerjoin(
                WorkspaceMemberModel,
                (WorkspaceMemberModel.workspace_id == WorkspaceModel.id)
                & (WorkspaceMemberModel.user_id == viewer.value),
            )
            .where(
                WorkspaceModel.organization_id == organization_id.value,
                WorkspaceModel.kind == WorkspaceKind.TEAM.value,
                WorkspaceModel.deleted_at.is_(None),
            )
            .order_by(func.lower(WorkspaceModel.name), WorkspaceModel.id)
        )
        if workspace_id is not None:
            statement = statement.where(WorkspaceModel.id == workspace_id.value)
        rows = (await self._session.execute(statement)).all()
        owners = await self._session.execute(
            select(WorkspaceMemberModel.workspace_id, UserModel.id, UserModel.username)
            .join(UserModel, UserModel.id == WorkspaceMemberModel.user_id)
            .where(
                WorkspaceMemberModel.workspace_id.in_([row[0].id for row in rows]),
                WorkspaceMemberModel.role == Role.OWNER.value,
            )
            .order_by(WorkspaceMemberModel.created_at, UserModel.id)
        )
        by_team: dict[Any, list[tuple[UserId, str | None]]] = {}
        for team_id, user_id, username in owners.all():
            by_team.setdefault(team_id, []).append((UserId(user_id), username))
        return [
            TeamSummary(
                workspace=_workspace(model),
                member_count=members,
                machine_count=machines,
                spend_month_usd=Decimal(spent),
                my_role=None if role is None else Role(role),
                owners=by_team.get(model.id, []),
            )
            for model, members, machines, spent, role in rows
        ]

    async def purgeable(self, cutoff: datetime, limit: int) -> list[OrganizationId]:
        rows = await self._session.scalars(
            select(OrganizationModel.id)
            .where(
                OrganizationModel.deleted_at < cutoff,
                ~exists().where(WorkspaceModel.organization_id == OrganizationModel.id),
            )
            .order_by(OrganizationModel.deleted_at, OrganizationModel.id)
            .limit(limit)
        )
        return [OrganizationId(identifier) for identifier in rows.all()]

    async def blocked_by_teams(self, cutoff: datetime) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(OrganizationModel)
            .where(
                OrganizationModel.deleted_at < cutoff,
                exists().where(WorkspaceModel.organization_id == OrganizationModel.id),
            )
        )
        return counted or 0

    async def hard_delete(self, organization_id: OrganizationId) -> None:
        await self._session.execute(
            delete(OrganizationModel).where(OrganizationModel.id == organization_id.value)
        )


def _by_value(identifier: WorkspaceId) -> Any:
    return identifier.value


class SqlAlchemyOrganizationActivityLog(OrganizationActivityLog):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        organization_id: OrganizationId,
        actor: UserId | None,
        action: OrgAction,
        details: dict[str, Any],
        at: datetime,
    ) -> None:
        self._session.add(
            OrganizationEventModel(
                organization_id=organization_id.value,
                actor_id=None if actor is None else actor.value,
                action=action.value,
                details=details,
                created_at=at,
            )
        )
        await self._session.flush()

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        deleted = await self._session.scalar(
            text("SELECT prune_organization_events(:cutoff, :limit)"),
            {"cutoff": cutoff, "limit": limit},
        )
        return int(deleted or 0)


class SqlAlchemyOrgInvitationRepository(OrgInvitationRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, invitation: OrgInvitation) -> OrgInvitation:
        model = OrganizationInvitationModel(
            organization_id=invitation.organization_id.value,
            email=invitation.email,
            role=invitation.role.value,
            team_id=None if invitation.team_id is None else invitation.team_id.value,
            team_role=None if invitation.team_role is None else invitation.team_role.value,
            token_hash=invitation.token_hash,
            invited_by=None if invitation.invited_by is None else invitation.invited_by.value,
            created_at=invitation.created_at,
            expires_at=invitation.expires_at,
        )
        self._session.add(model)
        await self._session.flush()
        return _invitation_to_domain(model)

    async def pending(self, organization_id: OrganizationId, now: datetime) -> list[OrgInvitation]:
        rows = await self._session.scalars(
            select(OrganizationInvitationModel)
            .where(
                OrganizationInvitationModel.organization_id == organization_id.value,
                OrganizationInvitationModel.accepted_at.is_(None),
                OrganizationInvitationModel.revoked_at.is_(None),
                OrganizationInvitationModel.expires_at > now,
            )
            .order_by(OrganizationInvitationModel.created_at.desc(), OrganizationInvitationModel.id)
        )
        return [_invitation_to_domain(model) for model in rows.all()]

    async def count_pending(self, organization_id: OrganizationId, now: datetime) -> int:
        counted = await self._session.scalar(
            select(func.count())
            .select_from(OrganizationInvitationModel)
            .where(
                OrganizationInvitationModel.organization_id == organization_id.value,
                OrganizationInvitationModel.accepted_at.is_(None),
                OrganizationInvitationModel.revoked_at.is_(None),
                OrganizationInvitationModel.expires_at > now,
            )
        )
        return counted or 0

    async def revoke(
        self, organization_id: OrganizationId, invitation_id: int, at: datetime
    ) -> bool:
        revoked = await self._session.execute(
            update(OrganizationInvitationModel)
            .where(
                OrganizationInvitationModel.id == invitation_id,
                OrganizationInvitationModel.organization_id == organization_id.value,
                OrganizationInvitationModel.accepted_at.is_(None),
                OrganizationInvitationModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(OrganizationInvitationModel.id)
        )
        return revoked.scalar_one_or_none() is not None

    async def revoke_for_email(
        self, organization_id: OrganizationId, email: str, at: datetime
    ) -> None:
        """Expired ones too: the partial unique index counts every row not accepted or revoked,
        whatever its expiry."""
        await self._session.execute(
            update(OrganizationInvitationModel)
            .where(
                OrganizationInvitationModel.organization_id == organization_id.value,
                OrganizationInvitationModel.email == email,
                OrganizationInvitationModel.accepted_at.is_(None),
                OrganizationInvitationModel.revoked_at.is_(None),
            )
            .values(revoked_at=at)
        )

    async def find_open(self, token_hash: str, now: datetime) -> OpenOrgInvitation | None:
        row = (
            await self._session.execute(
                select(
                    OrganizationInvitationModel,
                    OrganizationModel.name,
                    WorkspaceModel.name,
                    UserModel.username,
                )
                .join(
                    OrganizationModel,
                    OrganizationModel.id == OrganizationInvitationModel.organization_id,
                )
                .outerjoin(
                    WorkspaceModel,
                    (WorkspaceModel.id == OrganizationInvitationModel.team_id)
                    & (
                        WorkspaceModel.organization_id
                        == OrganizationInvitationModel.organization_id
                    )
                    & WorkspaceModel.deleted_at.is_(None),
                )
                .outerjoin(UserModel, UserModel.id == OrganizationInvitationModel.invited_by)
                .where(
                    OrganizationInvitationModel.token_hash == token_hash,
                    OrganizationInvitationModel.accepted_at.is_(None),
                    OrganizationInvitationModel.revoked_at.is_(None),
                    OrganizationInvitationModel.expires_at > now,
                    OrganizationModel.deleted_at.is_(None),
                )
            )
        ).one_or_none()
        if row is None:
            return None
        model, organization_name, team_name, inviter = row
        return OpenOrgInvitation(
            invitation=_invitation_to_domain(model),
            organization_name=organization_name,
            team_name=team_name,
            invited_by=inviter,
        )

    async def mark_accepted(self, invitation_id: int, at: datetime) -> bool:
        accepted = await self._session.execute(
            update(OrganizationInvitationModel)
            .where(
                OrganizationInvitationModel.id == invitation_id,
                OrganizationInvitationModel.accepted_at.is_(None),
                OrganizationInvitationModel.revoked_at.is_(None),
            )
            .values(accepted_at=at)
            .returning(OrganizationInvitationModel.id)
        )
        return accepted.scalar_one_or_none() is not None
