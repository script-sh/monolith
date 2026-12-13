from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from src.app.application.jobs.prune_tokens import FORENSIC_TAIL_DAYS, PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import GhostAccountMissingError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.users.value_objects.username import Username
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.value_objects import Role, WorkspaceName
from tests.unit.application.fakes import FakeAdvisoryLock
from tests.unit.application.playbook_fakes import FakePlaybookRepository
from tests.unit.application.workspace_fakes import FakeWorkspaceRepository, NoOrganizations

if TYPE_CHECKING:
    from src.app.domain.workspaces.value_objects import WorkspaceId
    from tests.unit.application.fakes import (
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

NOW = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
GRACE_DAYS = 30
GHOST = "ghost"


async def seed_ghost(users: FakeUserRepository) -> User:
    """What the migration seeds. The sweep refuses to run without it, because there would be
    nowhere to put the content the reassignment exists to preserve."""
    return await users.add(
        User(
            email=Email("ghost@ghost.invalid"),
            username=Username(GHOST),
            created_at=NOW,
            updated_at=NOW,
        )
    )


def survivors(users: FakeUserRepository) -> list[User]:
    """Everyone but the ghost, which is never purgeable: its deleted_at is permanently NULL,
    so list_purgeable cannot see it."""
    return [row for row in users.rows if row.username != Username(GHOST)]


async def deactivated(users: FakeUserRepository, *, days_ago: int, handle: str, email: str) -> User:
    user = await users.add(
        User(
            email=Email(email),
            username=Username(handle),
            created_at=NOW - timedelta(days=days_ago + 1),
            updated_at=NOW,
        )
    )
    user.soft_delete(NOW - timedelta(days=days_ago))
    return user


class FakeOwnedPlaybooks(FakePlaybookRepository):
    """Records the two purge predicates, which is what this job's correctness rests on.

    Written as complement-and-exact rather than two equality matches so that the pair covers
    every row whatever the column holds: an unrecognised value survives on the ghost instead
    of leaving a row behind that would wedge the sweep.
    """

    def __init__(self, owned: dict[int, list[str]] | None = None) -> None:
        super().__init__()
        # user id -> visibility of each playbook in their personal workspace
        self.owned = owned or {}
        self.order: list[str] = []
        self.workspaces = FakeWorkspaceRepository()

    def _owner(self, workspace_id: WorkspaceId) -> int:
        owner = self.workspaces.workspaces[workspace_id].personal_owner_id
        assert owner is not None
        return owner.value

    async def move_non_private(self, from_workspace: WorkspaceId, to_workspace: WorkspaceId) -> int:
        self.order.append("reassign")
        source, target = self._owner(from_workspace), self._owner(to_workspace)
        rows = self.owned.get(source, [])
        moved = [row for row in rows if row != "private"]
        self.owned[source] = [row for row in rows if row == "private"]
        self.owned.setdefault(target, []).extend(moved)
        return len(moved)

    async def delete_private_in(self, workspace_id: WorkspaceId) -> int:
        self.order.append("delete")
        owner = self._owner(workspace_id)
        rows = self.owned.get(owner, [])
        destroyed = [row for row in rows if row == "private"]
        self.owned[owner] = [row for row in rows if row != "private"]
        return len(destroyed)

    async def reassign_author(self, from_user: UserId, to_user: UserId) -> int:
        self.order.append("author")
        return 0


class TestPurgeAccounts:
    def build(
        self,
        users: FakeUserRepository,
        unit_of_work: FakeUnitOfWork,
        lock: FakeAdvisoryLock,
        playbooks: FakeOwnedPlaybooks | None = None,
        workspaces: FakeWorkspaceRepository | None = None,
    ) -> PurgeAccounts:
        playbooks = playbooks or FakeOwnedPlaybooks()
        if workspaces is not None:
            playbooks.workspaces = workspaces
        for user in users.rows:
            if user.id is not None and not any(
                w.personal_owner_id == user.id for w in playbooks.workspaces.workspaces.values()
            ):
                personal = Workspace.personal(user.id, NOW)
                playbooks.workspaces.workspaces[personal.id] = personal
                playbooks.workspaces.memberships[(personal.id, user.id)] = Membership(
                    personal.id, user.id, Role.OWNER, NOW
                )
        return PurgeAccounts(
            users,
            playbooks,
            playbooks.workspaces,
            NoOrganizations(),
            lock,
            unit_of_work,
            GRACE_DAYS,
            GHOST,
            batch_size=2,
        )

    async def test_it_erases_an_account_past_its_grace_period(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await seed_ghost(users)
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 1
        assert survivors(users) == []

    async def test_it_leaves_an_account_still_inside_its_grace_period(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Deactivation has to stay reversible for the whole window, or it is just deletion."""
        await seed_ghost(users)
        await deactivated(users, days_ago=29, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 0
        assert len(survivors(users)) == 1

    async def test_an_active_account_is_never_touched(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await seed_ghost(users)
        await users.add(
            User(
                email=Email("a@b.co"),
                username=Username("marat"),
                created_at=NOW,
                updated_at=NOW,
            )
        )

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 0
        assert len(survivors(users)) == 1

    async def test_the_handle_is_retired_before_the_row_goes(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """The reservation has to outlive the account, or the identity becomes reissuable."""
        await seed_ghost(users)
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert "marat" in users.retired
        assert Username("marat").skeleton in users.retired_skeletons

    async def test_it_works_through_more_accounts_than_one_batch(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await seed_ghost(users)
        for index in range(5):
            await deactivated(users, days_ago=31, handle=f"handle{index}", email=f"a{index}@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 5
        assert survivors(users) == []

    async def test_a_second_run_finds_nothing_left(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await seed_ghost(users)
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        purge = self.build(users, unit_of_work, FakeAdvisoryLock())
        await purge.execute(NOW)

        assert (await purge.execute(NOW)).purged == 0

    async def test_a_missing_ghost_stops_the_sweep_before_anything_is_deleted(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Without it there is nowhere to put the content the reassignment preserves, so
        continuing would delete exactly what this job exists to save. It refuses, and it
        refuses before the batch loop rather than partway through it."""
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        with pytest.raises(GhostAccountMissingError):
            await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert len(survivors(users)) == 1
        assert unit_of_work.commits == 0

    async def test_public_playbooks_move_to_the_ghost_and_private_ones_are_destroyed(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """A stranger's pull URL must not die because an author left - but a private
        playbook's title and context are the departing user's own words, and nobody else can
        pull a private link, so there is nothing to preserve and something to erase."""
        ghost = await seed_ghost(users)
        departing = await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        assert departing.id is not None
        assert ghost.id is not None
        playbooks = FakeOwnedPlaybooks({departing.id.value: ["public", "private", "public"]})

        report = await self.build(users, unit_of_work, FakeAdvisoryLock(), playbooks).execute(NOW)

        assert report.reassigned == 2
        assert report.destroyed == 1
        assert playbooks.owned[ghost.id.value] == ["public", "public"]
        assert playbooks.owned[departing.id.value] == []

    async def test_an_unrecognised_visibility_is_preserved_rather_than_destroyed(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """The two predicates are complement-and-exact rather than two equality matches, so
        between them they cover every row whatever the column holds. A database constraint
        makes a third value impossible; this makes it harmless if that constraint is ever
        dropped - and it fails towards keeping content, because an unrecognised value is not
        evidence that a row was private."""
        ghost = await seed_ghost(users)
        departing = await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        assert departing.id is not None
        assert ghost.id is not None
        playbooks = FakeOwnedPlaybooks({departing.id.value: ["somehow-neither"]})

        report = await self.build(users, unit_of_work, FakeAdvisoryLock(), playbooks).execute(NOW)

        assert report.destroyed == 0
        assert playbooks.owned[ghost.id.value] == ["somehow-neither"]
        # Nothing is left pointing at the departing user, so the hard delete cannot fail.
        assert playbooks.owned[departing.id.value] == []

    async def test_the_playbooks_are_settled_before_the_row_is_deleted(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Reverse the order and the hard delete raises on a foreign key that deliberately
        does not cascade - the designed failure, but only useful if it never fires on the
        normal path."""
        await seed_ghost(users)
        departing = await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        assert departing.id is not None
        playbooks = FakeOwnedPlaybooks({departing.id.value: ["public"]})

        await self.build(users, unit_of_work, FakeAdvisoryLock(), playbooks).execute(NOW)

        assert playbooks.order == ["reassign", "delete", "author"]

    async def test_it_exits_without_acting_when_the_lock_is_held(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Two sweeps doing the same work is worse than this one starting later."""
        await seed_ghost(users)
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock(available=False)).execute(
            NOW
        )

        assert report.skipped_locked
        assert report.purged == 0
        assert len(survivors(users)) == 1

    async def test_the_personal_workspace_goes_with_the_account(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Explicitly, after its playbooks are settled: its foreign key to the user does not
        cascade, so forgetting this would fail the sweep loudly rather than lose content."""
        await seed_ghost(users)
        departing = await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        assert departing.id is not None
        playbooks = FakeOwnedPlaybooks()

        await self.build(users, unit_of_work, FakeAdvisoryLock(), playbooks).execute(NOW)

        assert await playbooks.workspaces.personal_of(departing.id) is None
        assert playbooks.order == ["reassign", "delete", "author"]

    async def test_a_deleted_organisation_goes_only_after_the_restore_window(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await seed_ghost(users)
        workspaces = FakeWorkspaceRepository()
        expired = Workspace.team(WorkspaceName("Old"), at=NOW - timedelta(days=60))
        recent = Workspace.team(WorkspaceName("Recent"), at=NOW - timedelta(days=60))
        workspaces.workspaces[expired.id] = expired
        workspaces.workspaces[recent.id] = recent
        await workspaces.set_deleted(expired.id, NOW - timedelta(days=31))
        await workspaces.set_deleted(recent.id, NOW - timedelta(days=29))

        report = await self.build(
            users, unit_of_work, FakeAdvisoryLock(), workspaces=workspaces
        ).execute(NOW)

        assert report.teams == 1
        assert workspaces.hard_deleted == [expired.id]


class TestPruneRefreshTokens:
    def build(
        self,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
        lock: FakeAdvisoryLock,
    ) -> PruneRefreshTokens:
        return PruneRefreshTokens(refresh_tokens, lock, unit_of_work, batch_size=2)

    async def add_token(
        self, refresh_tokens: FakeRefreshTokenRepository, *, expired_days_ago: int
    ) -> None:
        await refresh_tokens.add(
            RefreshToken(
                jti=TokenJti.generate(),
                user_id=UserId(1),
                issued_at=NOW - timedelta(days=60),
                expires_at=NOW - timedelta(days=expired_days_ago),
            )
        )

    async def test_it_removes_long_expired_tokens(
        self, refresh_tokens: FakeRefreshTokenRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await self.add_token(refresh_tokens, expired_days_ago=FORENSIC_TAIL_DAYS + 1)

        report = await self.build(refresh_tokens, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.pruned == 1
        assert refresh_tokens.rows == {}

    async def test_it_keeps_a_forensic_tail(
        self, refresh_tokens: FakeRefreshTokenRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Pruning to the exact expiry would make a replayed expired token look unknown."""
        await self.add_token(refresh_tokens, expired_days_ago=FORENSIC_TAIL_DAYS - 1)

        report = await self.build(refresh_tokens, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.pruned == 0
        assert len(refresh_tokens.rows) == 1

    async def test_it_works_through_more_tokens_than_one_batch(
        self, refresh_tokens: FakeRefreshTokenRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        for _ in range(5):
            await self.add_token(refresh_tokens, expired_days_ago=30)

        report = await self.build(refresh_tokens, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.pruned == 5

    async def test_it_exits_without_acting_when_the_lock_is_held(
        self, refresh_tokens: FakeRefreshTokenRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await self.add_token(refresh_tokens, expired_days_ago=30)

        report = await self.build(
            refresh_tokens, unit_of_work, FakeAdvisoryLock(available=False)
        ).execute(NOW)

        assert report.skipped_locked
        assert len(refresh_tokens.rows) == 1
