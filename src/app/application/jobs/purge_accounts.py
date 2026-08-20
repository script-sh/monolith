from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.users.repositories.user_repository import UserRepository

logger = get_logger(__name__)

LOCK_NAME: Final = "job:purge-accounts"


@dataclass(frozen=True, slots=True)
class PurgeReport:
    purged: int
    skipped_locked: bool = False


class PurgeAccounts:
    """Erases accounts whose grace period has run out.

    Deactivation is reversible; this is the point where it stops being. The handle is
    retired first, so a departed identity cannot be reissued once the row that held it is
    gone - the reservation has to outlive the account, which is why it lives in its own
    table.
    """

    def __init__(
        self,
        users: UserRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        grace_period_days: int,
        batch_size: int = 100,
    ) -> None:
        self._users = users
        self._lock = lock
        self._unit_of_work = unit_of_work
        self._grace_period_days = grace_period_days
        self._batch_size = batch_size

    async def execute(self, now: datetime | None = None) -> PurgeReport:
        """Exits rather than waiting when another run holds the lock: two sweeps doing the
        same work is worse than this one starting a few minutes later."""
        if not await self._lock.try_acquire(LOCK_NAME):
            logger.info("Purge already running elsewhere; skipping this run")
            return PurgeReport(purged=0, skipped_locked=True)

        cutoff = (now or datetime.now(UTC)) - timedelta(days=self._grace_period_days)
        purged = 0
        while True:
            batch = await self._users.list_purgeable(cutoff, self._batch_size)
            if not batch:
                break
            for user in batch:
                if user.id is None:
                    continue
                if user.username is not None:
                    await self._users.retire_username(user.username)
                await self._users.hard_delete(user.id)
                purged += 1
            # Committed per batch, so an interrupted sweep keeps the work it has done and a
            # re-run simply carries on.
            await self._unit_of_work.commit()

        if purged:
            logger.info("Purged %d account(s) past the grace period", purged)
        return PurgeReport(purged=purged)
