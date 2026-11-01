from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from src.app.application.common.ports.event_bus import Signal
from src.app.application.common.ports.task_queue import TaskQueue
from src.app.infrastructure.persistence.sqlalchemy.models.task_model import TaskModel

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from src.app.application.common.ports.task_queue import Task
    from src.app.application.common.signals import CommitSignals
    from src.app.domain.workspaces.value_objects import WorkspaceId


class SqlAlchemyTaskQueue(TaskQueue):
    def __init__(self, session: AsyncSession, signals: CommitSignals) -> None:
        self._session = session
        self._signals = signals

    async def enqueue(
        self,
        task: Task,
        *,
        dedupe_key: str | None = None,
        run_at: datetime | None = None,
        workspace_id: WorkspaceId | None = None,
    ) -> None:
        values: dict[str, object] = {
            "id": uuid.uuid7(),
            "kind": task.kind,
            "payload": task.model_dump(mode="json"),
            "dedupe_key": dedupe_key,
            "workspace_id": None if workspace_id is None else workspace_id.value,
        }
        if run_at is not None:
            values["run_at"] = run_at
        await self._session.execute(
            insert(TaskModel)
            .values(**values)
            .on_conflict_do_nothing(
                index_elements=[TaskModel.kind, TaskModel.dedupe_key],
                index_where=text("state = 'queued' AND dedupe_key IS NOT NULL"),
            )
        )
        self._signals.after_commit(Signal.TASKS)
