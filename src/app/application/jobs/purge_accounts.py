from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import GhostAccountMissingError
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.users.repositories.user_repository import UserRepository

logger = get_logger(__name__)

LOCK_NAME: Final = "job:purge-accounts"


@dataclass(frozen=True, slots=True)
class PurgeReport:
    purged: int
    skipped_locked: bool = False
    reassigned: int = 0
    destroyed: int = 0


class PurgeAccounts:
    """Erases accounts whose grace period has run out.

    Deactivation is reversible; this is the point where it stops being. The handle is
    retired first, so a departed identity cannot be reissued once the row that held it is
    gone - the reservation has to outlive the account, which is why it lives in its own
    table.

    Authored content is settled before the row goes. What is not private moves to the ghost
    account, so that a stranger's `curl ... | bash` in CI does not break because an author
    left; what is private is destroyed with the account, because its title and context are
    the departing user's own words and nobody else can pull a private link.
    """

    def __init__(
        self,
        users: UserRepository,
        playbooks: PlaybookRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        grace_period_days: int,
        ghost_username: str,
        batch_size: int = 100,
    ) -> None:
        self._users = users
        self._playbooks = playbooks
        self._lock = lock
        self._unit_of_work = unit_of_work
        self._grace_period_days = grace_period_days
        self._ghost_username = ghost_username
        self._batch_size = batch_size

    async def execute(self, now: datetime | None = None) -> PurgeReport:
        """Exits rather than waiting when another run holds the lock: two sweeps doing the
        same work is worse than this one starting a few minutes later."""
        if not await self._lock.try_acquire(LOCK_NAME):
            logger.info("Purge already running elsewhere; skipping this run")
            return PurgeReport(purged=0, skipped_locked=True)

        # Before the loop, and before anything is deleted: without the ghost there is
        # nowhere to put the content this job exists to preserve, so the only safe answer is
        # to stop rather than to proceed and destroy it.
        ghost = await self._users.get_by_username(Username(self._ghost_username))
        if ghost is None or ghost.id is None:
            raise GhostAccountMissingError(self._ghost_username)

        cutoff = (now or datetime.now(UTC)) - timedelta(days=self._grace_period_days)
        purged = 0
        reassigned = 0
        destroyed = 0
        while True:
            batch = await self._users.list_purgeable(cutoff, self._batch_size)
            if not batch:
                break
            for user in batch:
                if user.id is None:
                    continue
                # Order is load-bearing. The handle is retired first because that is the step
                # whose omission cannot be repaired afterwards; the playbooks are settled
                # before the row goes, or the hard delete raises on a foreign key that
                # deliberately does not cascade.
                if user.username is not None:
                    await self._users.retire_username(user.username)
                reassigned += await self._playbooks.reassign_non_private_to(user.id, ghost.id)
                destroyed += await self._playbooks.delete_private_for_owner(user.id)
                await self._users.hard_delete(user.id)
                purged += 1
            # Committed per batch, so an interrupted sweep keeps the work it has done and a
            # re-run simply carries on.
            await self._unit_of_work.commit()

        if purged:
            logger.info(
                "Purged %d account(s) past the grace period; "
                "%d playbook(s) reassigned to %s, %d destroyed",
                purged,
                reassigned,
                self._ghost_username,
                destroyed,
            )
        return PurgeReport(purged=purged, reassigned=reassigned, destroyed=destroyed)
