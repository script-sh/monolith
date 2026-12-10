from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from src.app.application.ai.errors import AiProviderDisabledError
from src.app.application.ai.resolve import PlatformModel, PlatformTranscription, ResolveModel
from src.app.application.common.ports.ai_models import (
    AiRouting,
    AssignedChatModel,
    UnreachableAssignment,
)
from src.app.domain.ai.assignments import Purpose
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from src.app.domain.ai.chat_models import ModelRef

WORKSPACE = WorkspaceId(uuid.UUID("11111111-1111-1111-1111-111111111111"))


class Unreachable(AiRouting):
    async def assignment(
        self, workspace_id: WorkspaceId, purpose: Purpose
    ) -> UnreachableAssignment:
        return UnreachableAssignment(uuid.uuid4(), "vendor/m")

    async def chat_model(
        self, workspace_id: WorkspaceId, ref: ModelRef | None
    ) -> AssignedChatModel | None:
        return None


def every_fallback_open() -> ResolveModel:
    return ResolveModel(
        Unreachable(),
        platform=PlatformModel(None, "fake"),
        fallback=True,
        providers_enabled=True,
        agent_fallback=True,
        transcribe_platform=PlatformTranscription(None, "fake", Decimal("0.006")),
    )


@pytest.mark.parametrize(
    "purpose", [Purpose.GENERATE, Purpose.EXPLAIN, Purpose.ANALYZE, Purpose.TRANSCRIBE]
)
async def test_an_assignment_whose_provider_did_not_join_never_falls_back(
    purpose: Purpose,
) -> None:
    resolve = every_fallback_open()

    with pytest.raises(AiProviderDisabledError):
        await resolve.resolve(WORKSPACE, purpose, platform_allowed=True)
    assert await resolve.usable(WORKSPACE, purpose, platform_allowed=True) is None
