from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.ai.assignments import Purpose

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.ports.ai_models import Route
    from src.app.domain.workspaces.value_objects import WorkspaceId


class AgentRoute:
    def __init__(self, resolve: ResolveModel, platform_allowed: bool) -> None:
        self._resolve = resolve
        self._platform_allowed = platform_allowed

    async def route(self, workspace_id: WorkspaceId) -> Route | None:
        return await self._resolve.usable(
            workspace_id, Purpose.AGENT, platform_allowed=self._platform_allowed
        )

    async def available(self, workspace_id: WorkspaceId) -> bool:
        return await self.route(workspace_id) is not None
