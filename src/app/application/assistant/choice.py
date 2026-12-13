from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from src.app.application.ai.errors import EffortUnsupportedError, ModelNotAllowedError
from src.app.domain.assistant.mode import checked_choice

if TYPE_CHECKING:
    from src.app.application.ai.resolve import ResolveModel
    from src.app.application.common.ports.ai_models import AiRouting
    from src.app.domain.assistant.mode import ChatChoice
    from src.app.domain.workspaces.value_objects import WorkspaceId


class ChoiceCheck:
    def __init__(self, routing: AiRouting, resolve: ResolveModel) -> None:
        self._routing = routing
        self._resolve = resolve

    async def checked(self, workspace_id: WorkspaceId, choice: ChatChoice) -> ChatChoice:
        chosen = checked_choice(choice.mode, choice.targets)
        if choice.model is None and choice.effort is None:
            return chosen
        found = await self._routing.chat_model(workspace_id, choice.model)
        if found is None:
            raise ModelNotAllowedError
        if choice.effort is not None and not self._resolve.supports_effort(found):
            raise EffortUnsupportedError
        return replace(chosen, model=choice.model, effort=choice.effort)
