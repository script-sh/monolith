from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger
from src.app.domain.playbooks.repositories.machine_activity_repository import AUDIT_RETENTION

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.playbooks.repositories.machine_activity_repository import (
        MachineActivityRepository,
    )

logger = get_logger(__name__)

LOCK_NAME: Final = "job:prune-pulls"


@dataclass(frozen=True, slots=True)
class PrunePullsReport:
    pruned: int
    skipped_locked: bool = False


class PrunePullEvents:
    """The pull audit is kept 90 days (`MACHINES_SPEC.md` M15); every pull adds a row."""

    def __init__(
        self,
        activity: MachineActivityRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        batch_size: int = 5000,
    ) -> None:
        self._activity = activity
        self._lock = lock
        self._unit_of_work = unit_of_work
        self._batch_size = batch_size

    async def execute(self, now: datetime | None = None) -> PrunePullsReport:
        if not await self._lock.try_acquire(LOCK_NAME):
            logger.info("Pull prune already running elsewhere; skipping this run")
            return PrunePullsReport(pruned=0, skipped_locked=True)

        cutoff = (now or datetime.now(UTC)) - AUDIT_RETENTION
        pruned = 0
        while True:
            deleted = await self._activity.delete_pulls_before(cutoff, self._batch_size)
            await self._unit_of_work.commit()
            pruned += deleted
            if deleted < self._batch_size:
                break

        if pruned:
            logger.info("Pruned %d pull event(s)", pruned)
        return PrunePullsReport(pruned=pruned)
