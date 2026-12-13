from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, ClassVar, Self

from pydantic import model_validator

from src.app.application.common.ports.task_queue import Task
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from src.app.application.common.ports.task_queue import TaskQueue


class RefreshCatalogTask(Task):
    kind: ClassVar[str] = "ai.refresh_catalog"

    provider_id: uuid.UUID
    workspace_id: uuid.UUID | None = None
    organization_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_owner(self) -> Self:
        if (self.workspace_id is None) == (self.organization_id is None):
            raise ValueError("a refresh names a workspace or an organisation, not both")
        return self


async def enqueue_refresh(
    queue: TaskQueue,
    provider_id: uuid.UUID,
    *,
    workspace_id: uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
) -> None:
    await queue.enqueue(
        RefreshCatalogTask(
            provider_id=provider_id, workspace_id=workspace_id, organization_id=organization_id
        ),
        dedupe_key=f"catalog:{provider_id}",
        workspace_id=None if workspace_id is None else WorkspaceId(workspace_id),
    )
