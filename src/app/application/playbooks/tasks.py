from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar
from uuid import UUID

from src.app.application.common.ports.task_queue import Task

if TYPE_CHECKING:
    from src.app.application.common.ports.task_queue import TaskQueue
    from src.app.domain.playbooks.value_objects.identifiers import VersionId
    from src.app.domain.workspaces.value_objects import WorkspaceId


class AnalyzeVersionTask(Task):
    kind: ClassVar[str] = "analysis.analyze"

    version_id: UUID


async def schedule_analysis(
    tasks: TaskQueue, version_id: VersionId, workspace_id: WorkspaceId
) -> None:
    await tasks.enqueue(
        AnalyzeVersionTask(version_id=version_id.value),
        dedupe_key=str(version_id.value),
        workspace_id=workspace_id,
    )
