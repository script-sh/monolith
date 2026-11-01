from __future__ import annotations

from src.app.application.common.tasks import TaskRegistry
from src.app.application.playbooks.task_handlers import ANALYZE


def task_registry() -> TaskRegistry:
    return TaskRegistry([ANALYZE])
