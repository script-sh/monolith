from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from src.app.core.logging.logger import get_logger
from src.app.domain.users.errors.user_errors import GhostAccountMissingError
from src.app.domain.users.value_objects.username import Username
from src.app.domain.workspaces.entities import RESTORE_WINDOW
from src.app.domain.workspaces.errors import WorkspaceNotFoundError

if TYPE_CHECKING:
    from src.app.application.common.ports.advisory_lock import AdvisoryLock
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.domain.playbooks.repositories.playbook_repository import PlaybookRepository
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.workspaces.organizations import OrganizationRepository
    from src.app.domain.workspaces.repositories import WorkspaceRepository

logger = get_logger(__name__)

LOCK_NAME: Final = "job:purge-accounts"


@dataclass(frozen=True, slots=True)
class PurgeReport:
    purged: int
    skipped_locked: bool = False
    reassigned: int = 0
    destroyed: int = 0
    teams: int = 0
    organizations: int = 0


class PurgeAccounts:
    """Erases accounts whose grace period has run out.

    Deactivation is reversible; this is the point where it stops being. The handle is
    retired first, so a departed identity cannot be reissued once the row that held it is
    gone - the reservation has to outlive the account, which is why it lives in its own
    table.

    Authored content is settled before the row goes (WORKSPACES_SPEC K20). In the personal
    workspace, what is not private moves to the ghost's, so that a stranger's `curl ... | bash`
    in CI does not break because an author left; what is private is destroyed with the account,
    because its title and context are the departing user's own words and nobody else can pull
    a private link. What they wrote in a team stays there, with the ghost as author.

    Teams deleted longer ago than the restore window go in the same sweep, and then the
    organisations that held them: teams first, because a team row keeps its organisation alive
    (the foreign key is `NO ACTION`), so an organisation is purged only once none is left.
    """

    def __init__(
        self,
        users: UserRepository,
        playbooks: PlaybookRepository,
        workspaces: WorkspaceRepository,
        organizations: OrganizationRepository,
        lock: AdvisoryLock,
        unit_of_work: UnitOfWork,
        grace_period_days: int,
        ghost_username: str,
        batch_size: int = 100,
    ) -> None:
        self._users = users
        self._playbooks = playbooks
        self._workspaces = workspaces
        self._organizations = organizations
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
        ghost_workspace = await self._workspaces.personal_of(ghost.id)
        if ghost_workspace is None:
            raise GhostAccountMissingError(self._ghost_username)

        moment = now or datetime.now(UTC)
        cutoff = moment - timedelta(days=self._grace_period_days)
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
                personal = await self._workspaces.personal_of(user.id)
                if personal is None:
                    raise WorkspaceNotFoundError
                reassigned += await self._playbooks.move_non_private(
                    personal.id, ghost_workspace.id
                )
                destroyed += await self._playbooks.delete_private_in(personal.id)
                await self._playbooks.reassign_author(user.id, ghost.id)
                await self._workspaces.hard_delete(personal.id)
                await self._users.hard_delete(user.id)
                purged += 1
            # Committed per batch, so an interrupted sweep keeps the work it has done and a
            # re-run simply carries on.
            await self._unit_of_work.commit()

        teams = await self._purge_teams(moment - RESTORE_WINDOW)
        organizations = await self._purge_organizations(moment - RESTORE_WINDOW)
        if purged:
            logger.info(
                "Purged %d account(s) past the grace period; "
                "%d playbook(s) reassigned to %s, %d destroyed",
                purged,
                reassigned,
                self._ghost_username,
                destroyed,
            )
        return PurgeReport(
            purged=purged,
            reassigned=reassigned,
            destroyed=destroyed,
            teams=teams,
            organizations=organizations,
        )

    async def _purge_teams(self, cutoff: datetime) -> int:
        """Everything in them cascades: the owners chose to delete it and had the restore window
        to change their minds (K14)."""
        purged = 0
        while batch := await self._workspaces.purgeable(cutoff, self._batch_size):
            for workspace_id in batch:
                await self._workspaces.hard_delete(workspace_id)
            await self._unit_of_work.commit()
            purged += len(batch)
        if purged:
            logger.info("Purged %d team(s) past the restore window", purged)
        return purged

    async def _purge_organizations(self, cutoff: datetime) -> int:
        """Members, invitations, events and an organisation's own providers cascade. One that
        still holds a team row is skipped - its team was archived later than it was, and
        outlives it until its own window runs out."""
        purged = 0
        while batch := await self._organizations.purgeable(cutoff, self._batch_size):
            for organization_id in batch:
                await self._organizations.hard_delete(organization_id)
            await self._unit_of_work.commit()
            purged += len(batch)
        if purged:
            logger.info("Purged %d organisation(s) past the restore window", purged)
        waiting = await self._organizations.blocked_by_teams(cutoff)
        if waiting:
            logger.info("%d organisation(s) wait for an archived team to be purged", waiting)
        return purged
