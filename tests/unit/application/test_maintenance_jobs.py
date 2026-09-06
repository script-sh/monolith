from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from src.app.application.jobs.prune_tokens import FORENSIC_TAIL_DAYS, PruneRefreshTokens
from src.app.application.jobs.purge_accounts import PurgeAccounts
from src.app.domain.users.entities.refresh_token import RefreshToken
from src.app.domain.users.entities.user import User
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.token_jti import TokenJti
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.users.value_objects.username import Username
from tests.unit.application.fakes import FakeAdvisoryLock

if TYPE_CHECKING:
    from tests.unit.application.fakes import (
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

NOW = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
GRACE_DAYS = 30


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


class TestPurgeAccounts:
    def build(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork, lock: FakeAdvisoryLock
    ) -> PurgeAccounts:
        return PurgeAccounts(users, lock, unit_of_work, GRACE_DAYS, batch_size=2)

    async def test_it_erases_an_account_past_its_grace_period(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 1
        assert users.rows == []

    async def test_it_leaves_an_account_still_inside_its_grace_period(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Deactivation has to stay reversible for the whole window, or it is just deletion."""
        await deactivated(users, days_ago=29, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 0
        assert len(users.rows) == 1

    async def test_an_active_account_is_never_touched(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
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
        assert len(users.rows) == 1

    async def test_the_handle_is_retired_before_the_row_goes(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """The reservation has to outlive the account, or the identity becomes reissuable."""
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert "marat" in users.retired
        assert Username("marat").skeleton in users.retired_skeletons

    async def test_it_works_through_more_accounts_than_one_batch(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        for index in range(5):
            await deactivated(users, days_ago=31, handle=f"handle{index}", email=f"a{index}@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock()).execute(NOW)

        assert report.purged == 5
        assert users.rows == []

    async def test_a_second_run_finds_nothing_left(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")
        purge = self.build(users, unit_of_work, FakeAdvisoryLock())
        await purge.execute(NOW)

        assert (await purge.execute(NOW)).purged == 0

    async def test_it_exits_without_acting_when_the_lock_is_held(
        self, users: FakeUserRepository, unit_of_work: FakeUnitOfWork
    ) -> None:
        """Two sweeps doing the same work is worse than this one starting later."""
        await deactivated(users, days_ago=31, handle="marat", email="a@b.co")

        report = await self.build(users, unit_of_work, FakeAdvisoryLock(available=False)).execute(
            NOW
        )

        assert report.skipped_locked
        assert report.purged == 0
        assert len(users.rows) == 1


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
