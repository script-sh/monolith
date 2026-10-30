from __future__ import annotations

from typing import TYPE_CHECKING, Final

from src.app.application.common.policies.access_policy import Permission, assert_can

if TYPE_CHECKING:
    from src.app.application.common.policies.access_policy import Principal
    from src.app.domain.playbooks.projections import Overview
    from src.app.domain.playbooks.repositories.overview_repository import OverviewRepository
    from src.app.domain.workspaces.value_objects import WorkspaceId

TOP: Final = 5


class GetOverview:
    """One workspace at a time, like every listing."""

    def __init__(self, overview: OverviewRepository) -> None:
        self._overview = overview

    async def execute(self, actor: Principal, workspace_id: WorkspaceId | None = None) -> Overview:
        scope = workspace_id or actor.personal_workspace_id
        assert_can(actor, scope, Permission.VIEW)
        return await self._overview.for_workspace(scope, top=TOP)
