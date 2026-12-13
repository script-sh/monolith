"""A2: the organisation a team belongs to is read again under the team lock, because a detach may
commit between the unlocked read and the lock. Nobody may be added to a standalone team by this
route, and an archive restarts with the scope it now has."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.workspaces.organizations import AddTeamMember, lock_team
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.errors import OrganizationRequiredError
from src.app.domain.workspaces.organizations import Organization, OrganizationId, OrgRole
from src.app.domain.workspaces.value_objects import Role, WorkspaceName
from tests._doubles import principal
from tests.unit.application.fakes import FakeUnitOfWork
from tests.unit.application.workspace_fakes import (
    FakeWorkspaceRepository,
    NoOrganizations,
    RecordingActivityLog,
)

if TYPE_CHECKING:
    from src.app.domain.workspaces.value_objects import WorkspaceId

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
ORGANIZATION = OrganizationId.generate()
OWNER = UserId(1)
GUEST = UserId(2)


class LockedOrganizations(NoOrganizations):
    def __init__(self) -> None:
        self.locked: list[OrganizationId] = []

    async def lock(
        self, organization_id: OrganizationId, *, include_deleted: bool = False
    ) -> Organization | None:
        self.locked.append(organization_id)
        return Organization(organization_id, WorkspaceName("Acme"), NOW)

    async def role_of(
        self, organization_id: OrganizationId, user_id: UserId, *, include_deleted: bool = False
    ) -> OrgRole | None:
        return OrgRole.MEMBER


class DetachedWhileWaiting(FakeWorkspaceRepository):
    """The team leaves its organisation at the moment the lock is granted."""

    async def lock(
        self, workspace_id: WorkspaceId, *, include_deleted: bool = False
    ) -> Workspace | None:
        found = self.workspaces[workspace_id]
        if found.organization_id is not None:
            self.workspaces[workspace_id] = replace(found, organization_id=None)
        return await super().lock(workspace_id, include_deleted=include_deleted)


def _team_in_organization(workspaces: FakeWorkspaceRepository) -> Workspace:
    team = Workspace.team(WorkspaceName("Core"), ORGANIZATION, NOW)
    workspaces.workspaces[team.id] = team
    workspaces.memberships[(team.id, OWNER)] = Membership(team.id, OWNER, Role.OWNER, NOW)
    return team


async def test_adding_a_member_to_a_team_that_just_left_its_organisation_is_refused() -> None:
    workspaces = DetachedWhileWaiting()
    team = _team_in_organization(workspaces)
    unit_of_work = FakeUnitOfWork()

    with pytest.raises(OrganizationRequiredError):
        await AddTeamMember(
            LockedOrganizations(), workspaces, unit_of_work, RecordingActivityLog()
        ).execute(principal(OWNER, **{str(team.id): Role.OWNER}), team.id, GUEST, "viewer")

    assert (team.id, GUEST) not in workspaces.memberships
    assert unit_of_work.commits == 0


async def test_an_archive_that_met_a_detach_starts_again_under_the_scope_the_team_now_has() -> None:
    workspaces = DetachedWhileWaiting()
    team = _team_in_organization(workspaces)
    organizations = LockedOrganizations()
    unit_of_work = FakeUnitOfWork()

    locked = await lock_team(workspaces, organizations, unit_of_work, team.id, restoring=False)

    assert locked.organization_id is None
    assert organizations.locked == [ORGANIZATION]
    assert unit_of_work.rollbacks == 1
