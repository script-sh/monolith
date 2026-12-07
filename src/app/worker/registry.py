from __future__ import annotations

from src.app.application.capabilities.auto_apply import AUTO_APPLY
from src.app.application.change_requests.check_signing import SIGN_CHECKS
from src.app.application.change_requests.use_cases import ROLLOUT
from src.app.application.common.tasks import TaskRegistry
from src.app.application.playbooks.task_handlers import ANALYZE


def task_registry() -> TaskRegistry:
    return TaskRegistry([ANALYZE, ROLLOUT, SIGN_CHECKS, AUTO_APPLY])
