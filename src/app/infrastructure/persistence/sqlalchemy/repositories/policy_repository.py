from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from src.app.application.common.ports.pull_allowance import PullAllowance
from src.app.domain.playbooks.errors.playbook_errors import IpRuleExistsError
from src.app.domain.playbooks.repositories.version_policy_repository import (
    Release,
    VersionPolicyRepository,
)
from src.app.domain.playbooks.value_objects.ip_rule import IpRuleMode
from src.app.domain.playbooks.value_objects.link_limits import LinkLimits
from src.app.domain.workspaces.activity import ActivityEntry, ActivityLog
from src.app.domain.workspaces.policy import (
    DenyRule,
    WorkspaceIpRule,
    WorkspacePolicy,
    WorkspacePolicyRepository,
)
from src.app.domain.workspaces.value_objects import WorkspaceId
from src.app.infrastructure.persistence.sqlalchemy.models.playbook_model import (
    PlaybookVersionModel,
    PlaybookVersionStepModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.policy_model import (
    VersionLimitsModel,
    VersionReleaseModel,
    WorkspaceEventModel,
    WorkspaceIpRuleModel,
    WorkspacePolicyModel,
)
from src.app.infrastructure.persistence.sqlalchemy.models.step_model import StepModel
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from src.app.domain.playbooks.value_objects.identifiers import PlaybookId, VersionId
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.workspaces.activity import Action


def _ip_rule(model: WorkspaceIpRuleModel) -> WorkspaceIpRule:
    return WorkspaceIpRule(
        id=model.id,
        workspace_id=WorkspaceId(model.workspace_id),
        mode=IpRuleMode(model.mode),
        network=ipaddress.ip_network(str(model.cidr)),
        created_at=model.created_at,
    )


class SqlAlchemyWorkspacePolicyRepository(WorkspacePolicyRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, workspace_id: WorkspaceId) -> WorkspacePolicy:
        row = await self._session.get(WorkspacePolicyModel, workspace_id.value)
        if row is None:
            return WorkspacePolicy()
        return WorkspacePolicy.build(
            (DenyRule.parse(rule["kind"], rule["value"]) for rule in row.denylist),
            row.analysis_gate,
            four_eyes=row.four_eyes,
        )

    async def save(self, workspace_id: WorkspaceId, policy: WorkspacePolicy) -> None:
        values = {
            "denylist": [
                {"kind": rule.kind.value, "value": rule.value} for rule in policy.denylist
            ],
            "analysis_gate": policy.analysis_gate.value,
            "four_eyes": policy.four_eyes,
            "updated_at": func.now(),
        }
        statement = insert(WorkspacePolicyModel).values(workspace_id=workspace_id.value, **values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[WorkspacePolicyModel.workspace_id], set_=values
            )
        )

    async def ip_rules(self, workspace_id: WorkspaceId) -> list[WorkspaceIpRule]:
        rows = await self._session.scalars(
            select(WorkspaceIpRuleModel)
            .where(WorkspaceIpRuleModel.workspace_id == workspace_id.value)
            .order_by(WorkspaceIpRuleModel.created_at, WorkspaceIpRuleModel.id)
        )
        return [_ip_rule(row) for row in rows]

    async def add_ip_rule(self, rule: WorkspaceIpRule) -> WorkspaceIpRule:
        model = WorkspaceIpRuleModel(
            workspace_id=rule.workspace_id.value, mode=rule.mode.value, cidr=str(rule.network)
        )
        try:
            async with self._session.begin_nested():
                self._session.add(model)
                await self._session.flush()
        except IntegrityError as exc:
            raise IpRuleExistsError from exc
        await self._session.refresh(model)
        return _ip_rule(model)

    async def remove_ip_rule(
        self, workspace_id: WorkspaceId, rule_id: int
    ) -> WorkspaceIpRule | None:
        deleted = await self._session.scalars(
            delete(WorkspaceIpRuleModel)
            .where(
                WorkspaceIpRuleModel.id == rule_id,
                WorkspaceIpRuleModel.workspace_id == workspace_id.value,
            )
            .returning(WorkspaceIpRuleModel)
        )
        found = deleted.one_or_none()
        return None if found is None else _ip_rule(found)


class SqlAlchemyVersionPolicyRepository(VersionPolicyRepository):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def limits(self, version_id: VersionId) -> LinkLimits:
        row = await self._session.get(VersionLimitsModel, version_id.value)
        if row is None:
            return LinkLimits()
        return LinkLimits(
            expires_at=row.expires_at, max_pulls=row.max_pulls, pulls_used=row.pulls_used
        )

    async def save_limits(self, version_id: VersionId, limits: LinkLimits) -> None:
        values = {"expires_at": limits.expires_at, "max_pulls": limits.max_pulls}
        statement = insert(VersionLimitsModel).values(version_id=version_id.value, **values)
        await self._session.execute(
            statement.on_conflict_do_update(
                index_elements=[VersionLimitsModel.version_id], set_=values
            )
        )

    async def release(self, version_id: VersionId) -> Release | None:
        row = (
            await self._session.execute(
                select(VersionReleaseModel.released_at, UserModel.username)
                .outerjoin(UserModel, UserModel.id == VersionReleaseModel.released_by)
                .where(VersionReleaseModel.version_id == version_id.value)
            )
        ).one_or_none()
        return None if row is None else Release(released_by=row[1], released_at=row[0])

    async def add_release(self, version_id: VersionId, by: UserId, at: datetime) -> None:
        await self._session.execute(
            insert(VersionReleaseModel)
            .values(version_id=version_id.value, released_by=by.value, released_at=at)
            .on_conflict_do_nothing(index_elements=[VersionReleaseModel.version_id])
        )

    async def remove_release(self, version_id: VersionId) -> bool:
        deleted = await self._session.execute(
            delete(VersionReleaseModel)
            .where(VersionReleaseModel.version_id == version_id.value)
            .returning(VersionReleaseModel.version_id)
        )
        return deleted.scalar_one_or_none() is not None

    async def remove_releases_of(self, playbook_id: PlaybookId) -> None:
        await self._session.execute(
            delete(VersionReleaseModel).where(
                VersionReleaseModel.version_id.in_(
                    select(PlaybookVersionModel.id).where(
                        PlaybookVersionModel.playbook_id == playbook_id.value
                    )
                )
            )
        )

    async def payloads(self, version_id: VersionId) -> list[tuple[int, dict[str, Any]]]:
        rows = await self._session.execute(
            select(PlaybookVersionStepModel.step_index, StepModel.payload)
            .join(StepModel, StepModel.hash_id == PlaybookVersionStepModel.step_id)
            .where(PlaybookVersionStepModel.version_id == version_id.value)
            .order_by(PlaybookVersionStepModel.step_index)
        )
        return [(index, dict(payload)) for index, payload in rows.tuples()]


class SqlAlchemyPullAllowance(PullAllowance):
    """A session of its own per call, for the reason `SqlAlchemyPullCounter` gives. One
    conditional statement, so two pulls racing for the last use cannot both win."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def spend(self, version_id: VersionId) -> bool:
        async with self._session_factory.begin() as session:
            spent = await session.execute(
                update(VersionLimitsModel)
                .where(
                    VersionLimitsModel.version_id == version_id.value,
                    VersionLimitsModel.max_pulls.is_not(None),
                    VersionLimitsModel.pulls_used < VersionLimitsModel.max_pulls,
                )
                .values(pulls_used=VersionLimitsModel.pulls_used + 1)
                .returning(VersionLimitsModel.version_id)
            )
            return spent.scalar_one_or_none() is not None


class SqlAlchemyActivityLog(ActivityLog):
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        workspace_id: WorkspaceId,
        actor: UserId | None,
        action: Action,
        details: dict[str, Any],
        at: datetime,
    ) -> None:
        self._session.add(
            WorkspaceEventModel(
                workspace_id=workspace_id.value,
                actor_id=None if actor is None else actor.value,
                action=action.value,
                details=details,
                created_at=at,
            )
        )
        await self._session.flush()

    async def page(
        self, workspace_id: WorkspaceId, limit: int, offset: int
    ) -> tuple[list[ActivityEntry], int]:
        total = await self._session.scalar(
            select(func.count())
            .select_from(WorkspaceEventModel)
            .where(WorkspaceEventModel.workspace_id == workspace_id.value)
        )
        rows = await self._session.execute(
            select(WorkspaceEventModel, UserModel.username)
            .outerjoin(UserModel, UserModel.id == WorkspaceEventModel.actor_id)
            .where(WorkspaceEventModel.workspace_id == workspace_id.value)
            .order_by(WorkspaceEventModel.created_at.desc(), WorkspaceEventModel.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [
            ActivityEntry(
                id=event.id,
                action=event.action,
                actor=username,
                details=dict(event.details),
                created_at=event.created_at,
            )
            for event, username in rows.tuples()
        ], int(total or 0)

    async def delete_before(self, cutoff: datetime, limit: int) -> int:
        doomed = (
            select(WorkspaceEventModel.id)
            .where(WorkspaceEventModel.created_at < cutoff)
            .order_by(WorkspaceEventModel.created_at)
            .limit(limit)
        )
        deleted = await self._session.execute(
            delete(WorkspaceEventModel)
            .where(WorkspaceEventModel.id.in_(doomed.scalar_subquery()))
            .returning(WorkspaceEventModel.id)
        )
        return len(deleted.scalars().all())
