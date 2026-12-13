from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.common.ports.one_time_token import TokenPurpose
from src.app.application.users.use_cases.account_lifecycle import (
    ConfirmReactivation,
    DeactivateAccount,
)
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidReactivationTokenError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.username import Username
from tests.unit.application.workspace_fakes import FakeWorkspaceRepository, NoOrganizations

if TYPE_CHECKING:
    from src.app.application.users.services.access_revoker import AccessRevoker
    from tests.unit.application.conftest import FakeOneTimeTokens
    from tests.unit.application.fakes import (
        FakePasswordHasher,
        FakeRefreshTokenRepository,
        FakeTokenDenylist,
        FakeUnitOfWork,
        FakeUserRepository,
    )

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
NOW = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def deactivate(
    users: FakeUserRepository,
    refresh_tokens: FakeRefreshTokenRepository,
    hasher: FakePasswordHasher,
    access_revoker: AccessRevoker,
    unit_of_work: FakeUnitOfWork,
) -> DeactivateAccount:
    return DeactivateAccount(
        users,
        refresh_tokens,
        hasher,
        access_revoker,
        FakeWorkspaceRepository(),
        NoOrganizations(),
        unit_of_work,
    )


@pytest.fixture
def confirm(
    users: FakeUserRepository,
    one_time_tokens: FakeOneTimeTokens,
    unit_of_work: FakeUnitOfWork,
) -> ConfirmReactivation:
    return ConfirmReactivation(users, one_time_tokens, unit_of_work)


async def store(users: FakeUserRepository) -> User:
    return await users.add(
        User(
            email=Email(EMAIL),
            username=Username("marat"),
            password_hash=PasswordHash(f"hashed:{PASSWORD}"),
            created_at=NOW,
            updated_at=NOW,
        )
    )


class TestDeactivate:
    async def test_it_stamps_the_row_and_ends_sessions(
        self,
        deactivate: DeactivateAccount,
        users: FakeUserRepository,
        refresh_tokens: FakeRefreshTokenRepository,
        denylist: FakeTokenDenylist,
    ) -> None:
        user = await store(users)
        assert user.id is not None

        await deactivate.execute(user.id, PASSWORD)

        assert not user.is_active
        assert users.updates == 1
        assert refresh_tokens.active_count(user.id) == 0
        assert str(user.id.value) in denylist.cutoffs

    @pytest.mark.parametrize("password", ["wrong-password", "short"])
    async def test_a_bad_password_changes_nothing(
        self, deactivate: DeactivateAccount, users: FakeUserRepository, password: str
    ) -> None:
        """Including one too short to be valid: that is wrong, not malformed input."""
        user = await store(users)
        assert user.id is not None

        with pytest.raises(InvalidCredentialsError):
            await deactivate.execute(user.id, password)

        assert user.is_active
        assert users.updates == 0

    async def test_deactivating_twice_is_harmless(
        self, deactivate: DeactivateAccount, users: FakeUserRepository
    ) -> None:
        """The second call cannot find an active user, so it reads as bad credentials."""
        user = await store(users)
        assert user.id is not None
        await deactivate.execute(user.id, PASSWORD)

        with pytest.raises(InvalidCredentialsError):
            await deactivate.execute(user.id, PASSWORD)


class TestConfirmReactivation:
    async def test_it_clears_the_deactivation(
        self,
        confirm: ConfirmReactivation,
        deactivate: DeactivateAccount,
        users: FakeUserRepository,
        one_time_tokens: FakeOneTimeTokens,
    ) -> None:
        user = await store(users)
        assert user.id is not None
        await deactivate.execute(user.id, PASSWORD)
        token = await one_time_tokens.issue(
            TokenPurpose.ACCOUNT_REACTIVATION, str(user.id.value), 60
        )

        await confirm.execute(token)

        assert user.is_active

    async def test_an_unknown_token_is_refused(self, confirm: ConfirmReactivation) -> None:
        with pytest.raises(InvalidReactivationTokenError):
            await confirm.execute("made-up")

    async def test_a_token_for_an_active_account_is_refused(
        self,
        confirm: ConfirmReactivation,
        users: FakeUserRepository,
        one_time_tokens: FakeOneTimeTokens,
    ) -> None:
        """There is nothing to restore, and saying so would confirm the account exists."""
        user = await store(users)
        assert user.id is not None
        token = await one_time_tokens.issue(
            TokenPurpose.ACCOUNT_REACTIVATION, str(user.id.value), 60
        )

        with pytest.raises(InvalidReactivationTokenError):
            await confirm.execute(token)

    async def test_a_malformed_subject_is_refused_rather_than_crashing(
        self, confirm: ConfirmReactivation, one_time_tokens: FakeOneTimeTokens
    ) -> None:
        token = await one_time_tokens.issue(TokenPurpose.ACCOUNT_REACTIVATION, "not-a-number", 60)

        with pytest.raises(InvalidReactivationTokenError):
            await confirm.execute(token)

    async def test_a_wrong_purpose_is_refused(
        self, confirm: ConfirmReactivation, one_time_tokens: FakeOneTimeTokens
    ) -> None:
        token = await one_time_tokens.issue(TokenPurpose.PASSWORD_RESET, "1", 60)

        with pytest.raises(InvalidReactivationTokenError):
            await confirm.execute(token)
