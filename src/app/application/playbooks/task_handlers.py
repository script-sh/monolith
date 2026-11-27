from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Final

from src.app.application.common.ports.task_queue import PermanentTaskError
from src.app.application.common.tasks import Registration, TaskPolicy
from src.app.application.playbooks.tasks import AnalyzeVersionTask
from src.app.domain.playbooks.value_objects.identifiers import VersionId

if TYPE_CHECKING:
    from src.app.application.common.ports.task_queue import Task
    from src.app.application.playbooks.use_cases.analyze_version import AnalyzeVersion


class AnalyzeVersionHandler:
    def __init__(self, analyze: AnalyzeVersion) -> None:
        self._analyze = analyze

    async def handle(self, task: Task) -> None:
        if not isinstance(task, AnalyzeVersionTask):
            raise PermanentTaskError(task.kind)
        await self._analyze.execute(VersionId(task.version_id))


ANALYZE: Final = Registration(
    AnalyzeVersionTask,
    AnalyzeVersionHandler,
    TaskPolicy(lease=timedelta(seconds=120), concurrency=2, fair=True),
)
