from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger
from src.app.domain.workspaces.activity import ACTIVITY_RETENTION
from src.app.domain.workspaces.notifications import NOTIFICATION_RETENTION
from src.app.domain.workspaces.organizations import ORGANIZATION_EVENT_RETENTION

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.workspaces.activity import ActivityLog
    from src.app.domain.workspaces.notifications import NotificationRepository
    from src.app.domain.workspaces.organizations import OrganizationActivityLog

logger = get_logger(__name__)

LOCK_NAME: Final = "job:prune-activity"


@dataclass(frozen=True, slots=True)
class PruneActivityReport:
    pruned: int
    skipped_locked: bool = False


class PruneActivity:
    """The activity log is kept a year (`POLICIES_SPEC.md` P11), so is an organisation's
    (`ORGANIZATIONS_SPEC.md` D19); notifications and their deliveries 30 days
    (`NOTIFICATIONS_SPEC.md` N11)."""

    def __init__(
        self,
        activity: ActivityLog,
        organization_activity: OrganizationActivityLog,
        notifications: NotificationRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        batch_size: int = 5000,
    ) -> None:
        self._activity = activity
        self._organization_activity = organization_activity
        self._notifications = notifications
        self._lock = lock
        self._unit_of_work = unit_of_work
        self._batch_size = batch_size

    async def execute(self, now: datetime | None = None) -> PruneActivityReport:
        if not await self._lock.try_acquire(LOCK_NAME):
            logger.info("Activity prune already running elsewhere; skipping this run")
            return PruneActivityReport(pruned=0, skipped_locked=True)

        moment = now or datetime.now(UTC)
        pruned = 0
        for delete, cutoff in (
            (self._activity.delete_before, moment - ACTIVITY_RETENTION),
            (self._organization_activity.delete_before, moment - ORGANIZATION_EVENT_RETENTION),
            (self._notifications.delete_before, moment - NOTIFICATION_RETENTION),
        ):
            while True:
                deleted = await delete(cutoff, self._batch_size)
                await self._unit_of_work.commit()
                pruned += deleted
                if deleted < self._batch_size:
                    break

        if pruned:
            logger.info("Pruned %d activity entr(ies)", pruned)
        return PruneActivityReport(pruned=pruned)
