from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, ClassVar

from src.app.application.common.ports.task_queue import Task
from src.app.domain.workspaces.value_objects import WorkspaceId

if TYPE_CHECKING:
    from src.app.application.common.ports.task_queue import TaskQueue


class RefreshCatalogTask(Task):
    kind: ClassVar[str] = "ai.refresh_catalog"

    provider_id: uuid.UUID
    workspace_id: uuid.UUID


async def enqueue_refresh(
    queue: TaskQueue, provider_id: uuid.UUID, workspace_id: uuid.UUID
) -> None:
    await queue.enqueue(
        RefreshCatalogTask(provider_id=provider_id, workspace_id=workspace_id),
        dedupe_key=f"catalog:{provider_id}",
        workspace_id=WorkspaceId(workspace_id),
    )
