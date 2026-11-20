from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from src.app.application.common.ports.ai_models import RouteSource
from src.app.domain.ai.assignments import Purpose
from src.app.domain.assistant.audio import MAX_AUDIO_BYTES, MAX_AUDIO_MS

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.policies.access_policy import Principal
    from src.app.application.common.ports.ai_allowance import AiAllowance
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


@dataclass(frozen=True, slots=True)
class DictationView:
    usable: bool
    source: Literal["workspace", "platform", "none"]
    max_seconds: int
    max_bytes: int
    platform_billed: bool = False


class DictationRoute:
    def __init__(self, resolve: ResolveModel, allowance: AiAllowance, enabled: bool) -> None:
        self._resolve = resolve
        self._allowance = allowance
        self._enabled = enabled

    async def view(
        self, actor: Principal, workspace_id: WorkspaceId, *, assistant_enabled: bool
    ) -> DictationView:
        route = (
            await self._resolve.usable(workspace_id, Purpose.TRANSCRIBE, platform_allowed=True)
            if self._enabled and assistant_enabled
            else None
        )
        billed = route is not None and route.source is RouteSource.PLATFORM and not route.offline
        usable = route is not None
        if billed and usable:
            spent = await self._allowance.spent(actor.user_id.value)
            usable = spent is None or spent < self._allowance.limit_usd
        return DictationView(
            usable=usable,
            source="none" if route is None else route.source.value,
            max_seconds=MAX_AUDIO_MS // 1000,
            max_bytes=MAX_AUDIO_BYTES,
            platform_billed=billed,
        )
