"""The sweeps against a real Postgres, where the foreign keys and the lock are real."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from dishka import Scope
from sqlalchemy import create_engine, text

from src.app.application.common.ports.unit_of_work import UnitOfWork
from src.app.application.jobs.prune_tokens import FORENSIC_TAIL_DAYS, PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.core.di.container import make_container
from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.entities.user import User
from src.app.domain.users.repositories.refresh_token_repository import RefreshTokenRepository
from src.app.domain.users.repositories.user_repository import UserRepository
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.username import Username
from src.app.domain.workspaces.entities import Membership, Workspace
from src.app.domain.workspaces.repositories import WorkspaceRepository
from src.app.domain.workspaces.value_objects import Role
from tests.conftest import seed_system_rows, settings_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from dishka import AsyncContainer

    from src.app.domain.users.value_objects.user_id import UserId

pytestmark = pytest.mark.integration


async def _give_personal_workspace(scope: AsyncContainer, user_id: UserId) -> None:
    """What registration does beside `users.add`, which these tests call directly."""
    personal = Workspace.personal(user_id, NOW)
    await (await scope.get(WorkspaceRepository)).add(
        personal, Membership(personal.id, user_id, Role.OWNER, NOW)
    )


NOW = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)


@pytest.fixture
async def container(migrated_url: str) -> AsyncIterator[AsyncContainer]:
    engine = create_engine(migrated_url)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("TRUNCATE refresh_tokens, retired_usernames, users RESTART IDENTITY CASCADE")
            )
            seed_system_rows(connection)
    finally:
        engine.dispose()

    built = make_container(settings_for(migrated_url))
    try:
        yield built
    finally:
        await built.close()


async def seed_deactivated_user_with_tokens(container: AsyncContainer, days_ago: int) -> None:
    async with container(scope=Scope.REQUEST) as scope:
        users = await scope.get(UserRepository)
        tokens = await scope.get(RefreshTokenRepository)
        user = await users.add(
            User(
                email=Email("a@b.co"),
                username=Username("marat"),
                created_at=NOW - timedelta(days=90),
                updated_at=NOW,
            )
        )
        assert user.id is not None
        await _give_personal_workspace(scope, user.id)
        await tokens.add(
            RefreshToken(
                jti=TokenJti.generate(),
                user_id=user.id,
                issued_at=NOW - timedelta(days=90),
                expires_at=NOW + timedelta(days=1),
            )
        )
        user.soft_delete(NOW - timedelta(days=days_ago))
        await users.update(user)
        await (await scope.get(UnitOfWork)).commit()


async def test_a_user_holding_refresh_tokens_hard_deletes_cleanly(
    container: AsyncContainer,
) -> None:
    """The foreign key defaulted to NO ACTION, which made this fail outright - the reason
    the purge job needed a migration before it could work at all."""
    await seed_deactivated_user_with_tokens(container, days_ago=31)

    async with container(scope=Scope.REQUEST) as scope:
        report = await (await scope.get(PurgeAccounts)).execute(NOW)

    assert report.purged == 1


async def test_the_cascade_takes_the_tokens_with_it(container: AsyncContainer) -> None:
    await seed_deactivated_user_with_tokens(container, days_ago=31)

    async with container(scope=Scope.REQUEST) as scope:
        await (await scope.get(PurgeAccounts)).execute(NOW)

    async with container(scope=Scope.REQUEST) as scope:
        session = await scope.get(
            __import__("sqlalchemy.ext.asyncio", fromlist=["AsyncSession"]).AsyncSession
        )
        assert await session.scalar(text("SELECT count(*) FROM refresh_tokens")) == 0
        # Excluding the ghost, which is seeded by the migration, never soft-deleted and
        # therefore never purgeable. Asserting a bare count of 1 would encode how many
        # system rows happen to exist today and get "corrected" back the moment a second
        # one appears.
        assert (
            await session.scalar(
                text("SELECT count(*) FROM users WHERE username IS DISTINCT FROM 'ghost'")
            )
            == 0
        )


async def test_the_handle_is_retired_and_cannot_be_taken_again(
    container: AsyncContainer,
) -> None:
    await seed_deactivated_user_with_tokens(container, days_ago=31)

    async with container(scope=Scope.REQUEST) as scope:
        await (await scope.get(PurgeAccounts)).execute(NOW)

    async with container(scope=Scope.REQUEST) as scope:
        users = await scope.get(UserRepository)
        assert await users.username_retired(Username("marat"))
        assert await users.confusable_exists(Username("marat"))


async def test_an_account_inside_its_grace_period_survives(container: AsyncContainer) -> None:
    await seed_deactivated_user_with_tokens(container, days_ago=29)

    async with container(scope=Scope.REQUEST) as scope:
        report = await (await scope.get(PurgeAccounts)).execute(NOW)

    assert report.purged == 0


async def test_running_the_purge_twice_is_idempotent(container: AsyncContainer) -> None:
    await seed_deactivated_user_with_tokens(container, days_ago=31)

    async with container(scope=Scope.REQUEST) as scope:
        await (await scope.get(PurgeAccounts)).execute(NOW)
    async with container(scope=Scope.REQUEST) as scope:
        second = await (await scope.get(PurgeAccounts)).execute(NOW)

    assert second.purged == 0


async def test_a_held_lock_makes_a_concurrent_run_stand_down(
    container: AsyncContainer,
) -> None:
    """Proved against Postgres, since the lock is a database primitive rather than ours."""
    await seed_deactivated_user_with_tokens(container, days_ago=31)

    async with container(scope=Scope.REQUEST) as holder:
        first = await (await holder.get(PurgeAccounts)).execute(NOW)
        assert not first.skipped_locked

        await seed_deactivated_user_with_tokens(container, days_ago=31)
        async with container(scope=Scope.REQUEST) as other:
            second = await (await other.get(PurgeAccounts)).execute(NOW)

    assert second.skipped_locked
    assert second.purged == 0


async def test_expired_tokens_are_pruned_past_the_forensic_tail(
    container: AsyncContainer,
) -> None:
    async with container(scope=Scope.REQUEST) as scope:
        users = await scope.get(UserRepository)
        tokens = await scope.get(RefreshTokenRepository)
        user = await users.add(
            User(
                email=Email("a@b.co"),
                username=Username("marat"),
                created_at=NOW,
                updated_at=NOW,
            )
        )
        assert user.id is not None
        await _give_personal_workspace(scope, user.id)
        for age in (FORENSIC_TAIL_DAYS + 5, FORENSIC_TAIL_DAYS - 1):
            await tokens.add(
                RefreshToken(
                    jti=TokenJti.generate(),
                    user_id=user.id,
                    issued_at=NOW - timedelta(days=90),
                    expires_at=NOW - timedelta(days=age),
                )
            )
        await (await scope.get(UnitOfWork)).commit()

    async with container(scope=Scope.REQUEST) as scope:
        report = await (await scope.get(PruneRefreshTokens)).execute(NOW)

    assert report.pruned == 1
