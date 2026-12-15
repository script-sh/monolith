from __future__ import annotations

from src.app.application.ai.catalog import REFRESH_CATALOG
from src.app.application.change_requests.check_signing import SIGN_CHECKS
from src.app.application.change_requests.use_cases import ROLLOUT
from src.app.application.common.tasks import TaskRegistry
from src.app.application.fleet.changes import CHANGES
from src.app.application.fleet.health import HEALTH
from src.app.application.fleet.inventory import INVENTORY_STORED
from src.app.application.fleet.recommendations import RECOMMEND
from src.app.application.playbooks.task_handlers import ANALYZE


def task_registry() -> TaskRegistry:
    return TaskRegistry(
        [
            ANALYZE,
            ROLLOUT,
            SIGN_CHECKS,
            REFRESH_CATALOG,
            INVENTORY_STORED,
            RECOMMEND,
            HEALTH,
            CHANGES,
        ]
    )
