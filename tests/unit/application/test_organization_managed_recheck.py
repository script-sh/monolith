"""A provider write on a team's own path reads the team's scope again under the team lock: a
move into an organisation may commit between the caller's checks and the lock, and from then on
the organisation owns the providers (`ORGANIZATIONS_SPEC.md` §6.4, edge 9g)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.ai.providers import lock_standalone
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.errors import OrganizationManagedError
from src.app.domain.workspaces.organizations import OrganizationId
from src.app.domain.workspaces.value_objects import Role, WorkspaceName
from tests.unit.application.workspace_fakes import FakeWorkspaceRepository

if TYPE_CHECKING:
    from src.app.domain.workspaces.value_objects import WorkspaceId

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
OWNER = UserId(1)


class MovedInWhileWaiting(FakeWorkspaceRepository):
    """The team enters an organisation at the moment its lock is granted."""

    async def lock(
        self, workspace_id: WorkspaceId, *, include_deleted: bool = False
    ) -> Workspace | None:
        found = self.workspaces[workspace_id]
        self.workspaces[workspace_id] = replace(found, organization_id=OrganizationId.generate())
        return await super().lock(workspace_id, include_deleted=include_deleted)


async def test_a_team_that_moved_in_while_the_write_waited_is_refused_not_written() -> None:
    workspaces = MovedInWhileWaiting()
    team = Workspace.team(WorkspaceName("Core"), None, NOW)
    workspaces.workspaces[team.id] = team
    workspaces.memberships[(team.id, OWNER)] = Membership(team.id, OWNER, Role.OWNER, NOW)

    with pytest.raises(OrganizationManagedError):
        await lock_standalone(workspaces, team.id)


async def test_a_standalone_team_passes_the_lock() -> None:
    workspaces = FakeWorkspaceRepository()
    team = Workspace.team(WorkspaceName("Core"), None, NOW)
    workspaces.workspaces[team.id] = team

    await lock_standalone(workspaces, team.id)
