from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.application.users.services.account_mailer import AccountMailer
from src.app.application.users.use_cases.change_password import ChangePassword
from src.app.application.users.use_cases.reset_password import RequestPasswordReset, ResetPassword
from src.app.application.users.use_cases.verify_email import (
    ConfirmEmailVerification,
    RequestEmailVerification,
)
from src.app.core.config.settings import EmailSettings, TokenTtlSettings
from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import (
    InvalidCredentialsError,
    InvalidResetTokenError,
    InvalidVerificationTokenError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.application.users.services.access_revoker import AccessRevoker
    from src.app.application.users.services.auth_throttle import AuthThrottle
    from tests.unit.application.conftest import FakeOneTimeTokens, RecordingEmailSender
    from tests.unit.application.fakes import (
        FakeCache,
        FakePasswordHasher,
        FakeRefreshTokenRepository,
        FakeUnitOfWork,
        FakeUserRepository,
    )

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
NEW_PASSWORD = "battery-staple-9"
USER_ID = UserId(1)


@pytest.fixture
def verification_request(
    users: FakeUserRepository, mailer: AccountMailer, throttle: AuthThrottle
) -> RequestEmailVerification:
    return RequestEmailVerification(users, mailer, throttle)


@pytest.fixture
def reset_request(
    users: FakeUserRepository, mailer: AccountMailer, throttle: AuthThrottle
) -> RequestPasswordReset:
    return RequestPasswordReset(users, mailer, throttle)


@pytest.fixture
def reset_case(
    users: FakeUserRepository,
    refresh_tokens: FakeRefreshTokenRepository,
    one_time_tokens: FakeOneTimeTokens,
    hasher: FakePasswordHasher,
    access_revoker: AccessRevoker,
    unit_of_work: FakeUnitOfWork,
) -> ResetPassword:
    return ResetPassword(
        users, refresh_tokens, one_time_tokens, hasher, access_revoker, unit_of_work
    )


@pytest.fixture
def mailer(
    one_time_tokens: FakeOneTimeTokens, sender: RecordingEmailSender, cache: FakeCache
) -> AccountMailer:
    return AccountMailer(
        one_time_tokens,
        sender,  # type: ignore[arg-type]
        cache,
        EmailSettings(_env_file=None),
        TokenTtlSettings(_env_file=None),
    )


async def store_user(
    users: FakeUserRepository, hasher: FakePasswordHasher, *, verified: bool = False
) -> User:
    now = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
    user = await users.add(
        User(
            email=Email(EMAIL),
            password_hash=PasswordHash(f"hashed:{PASSWORD}"),
            created_at=now,
            updated_at=now,
        )
    )
    if verified:
        user.verify_email()
    return user


class TestEmailVerification:
    async def test_it_mails_a_link(
        self,
        verification_request: RequestEmailVerification,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
    ) -> None:
        user = await store_user(users, hasher)

        await verification_request.execute(user.id or USER_ID)

        assert len(sender.sent) == 1
        assert sender.sent[0][0] == EMAIL

    async def test_an_already_verified_address_is_not_mailed_again(
        self,
        verification_request: RequestEmailVerification,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
    ) -> None:
        """Otherwise a repeat press keeps mailing an address with nothing left to prove."""
        user = await store_user(users, hasher, verified=True)

        await verification_request.execute(user.id or USER_ID)

        assert sender.sent == []

    async def test_an_unknown_user_is_silent(
        self,
        verification_request: RequestEmailVerification,
        users: FakeUserRepository,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
    ) -> None:
        await verification_request.execute(UserId(999))

        assert sender.sent == []

    async def test_confirming_stamps_the_address(
        self,
        verification_request: RequestEmailVerification,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        one_time_tokens: FakeOneTimeTokens,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)
        await verification_request.execute(user.id or USER_ID)
        token = next(iter(one_time_tokens.issued))

        await ConfirmEmailVerification(users, one_time_tokens, unit_of_work).execute(token)

        assert user.is_email_verified
        assert users.updates == 1
        assert unit_of_work.commits == 1

    async def test_a_token_cannot_be_redeemed_twice(
        self,
        verification_request: RequestEmailVerification,
        reset_request: RequestPasswordReset,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        one_time_tokens: FakeOneTimeTokens,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)
        await verification_request.execute(user.id or USER_ID)
        token = next(iter(one_time_tokens.issued))
        confirm = ConfirmEmailVerification(users, one_time_tokens, unit_of_work)
        await confirm.execute(token)

        with pytest.raises(InvalidVerificationTokenError):
            await confirm.execute(token)

    async def test_an_unknown_token_is_refused(
        self,
        reset_request: RequestPasswordReset,
        users: FakeUserRepository,
        one_time_tokens: FakeOneTimeTokens,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        with pytest.raises(InvalidVerificationTokenError):
            await ConfirmEmailVerification(users, one_time_tokens, unit_of_work).execute("nope")


class TestPasswordReset:
    async def test_an_unknown_address_is_silent(
        self,
        reset_request: RequestPasswordReset,
        users: FakeUserRepository,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
    ) -> None:
        await reset_request.execute("nobody@example.com")

        assert sender.sent == []

    @pytest.mark.parametrize("address", ["not-an-email", "", "   ", "@", "a@b"])
    async def test_a_malformed_address_is_silent_rather_than_a_validation_error(
        self,
        reset_request: RequestPasswordReset,
        reset_case: ResetPassword,
        users: FakeUserRepository,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
        address: str,
    ) -> None:
        await reset_request.execute(address)

        assert sender.sent == []

    async def test_an_account_with_no_password_is_silent(
        self,
        reset_request: RequestPasswordReset,
        reset_case: ResetPassword,
        users: FakeUserRepository,
        mailer: AccountMailer,
        sender: RecordingEmailSender,
    ) -> None:
        """No password and an address nobody proved: the ghost is such an account. A verified
        one is mailed, which is how an account opened through a provider sets a password."""
        now = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
        await users.add(User(email=Email(EMAIL), created_at=now, updated_at=now))

        await reset_request.execute(EMAIL)

        assert sender.sent == []

    async def test_a_second_request_inside_the_cooldown_is_suppressed(
        self,
        reset_request: RequestPasswordReset,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        sender: RecordingEmailSender,
    ) -> None:
        await store_user(users, hasher)

        await reset_request.execute(EMAIL)
        await reset_request.execute(EMAIL)

        assert len(sender.sent) == 1

    async def test_a_reset_replaces_the_password_and_ends_every_session(
        self,
        reset_request: RequestPasswordReset,
        reset_case: ResetPassword,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        one_time_tokens: FakeOneTimeTokens,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)
        await reset_request.execute(EMAIL)
        token = next(iter(one_time_tokens.issued))

        await reset_case.execute(token, NEW_PASSWORD)

        assert user.password_hash == PasswordHash(f"hashed:{NEW_PASSWORD}")
        assert users.updates == 1
        assert refresh_tokens.active_count(user.id or USER_ID) == 0

    async def test_a_weak_new_password_is_rejected_before_the_token_is_spent(
        self,
        verification_request: RequestEmailVerification,
        reset_request: RequestPasswordReset,
        reset_case: ResetPassword,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        one_time_tokens: FakeOneTimeTokens,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        """Spending it first would burn the user's only link on a typo."""
        await store_user(users, hasher)
        await reset_request.execute(EMAIL)
        token = next(iter(one_time_tokens.issued))

        with pytest.raises(WeakPasswordError):
            await reset_case.execute(token, "short")

        assert token in one_time_tokens.issued

    async def test_a_verification_token_cannot_reset_a_password(
        self,
        verification_request: RequestEmailVerification,
        reset_case: ResetPassword,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        mailer: AccountMailer,
        one_time_tokens: FakeOneTimeTokens,
        refresh_tokens: FakeRefreshTokenRepository,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)
        await verification_request.execute(user.id or USER_ID)
        token = next(iter(one_time_tokens.issued))

        with pytest.raises(InvalidResetTokenError):
            await reset_case.execute(token, NEW_PASSWORD)


class TestChangePassword:
    async def test_it_replaces_the_password_and_ends_every_session(
        self,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        refresh_tokens: FakeRefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)

        await ChangePassword(users, refresh_tokens, hasher, access_revoker, unit_of_work).execute(
            user.id or USER_ID, PASSWORD, NEW_PASSWORD
        )

        assert user.password_hash == PasswordHash(f"hashed:{NEW_PASSWORD}")
        assert refresh_tokens.active_count(user.id or USER_ID) == 0
        assert users.updates == 1

    async def test_a_wrong_current_password_changes_nothing(
        self,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        refresh_tokens: FakeRefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)

        with pytest.raises(InvalidCredentialsError):
            await ChangePassword(
                users, refresh_tokens, hasher, access_revoker, unit_of_work
            ).execute(user.id or USER_ID, "wrong", NEW_PASSWORD)

        assert user.password_hash == PasswordHash(f"hashed:{PASSWORD}")
        assert users.updates == 0

    async def test_an_account_with_no_password_is_refused(
        self,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        refresh_tokens: FakeRefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        now = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
        user = await users.add(User(email=Email(EMAIL), created_at=now, updated_at=now))

        with pytest.raises(InvalidCredentialsError):
            await ChangePassword(
                users, refresh_tokens, hasher, access_revoker, unit_of_work
            ).execute(user.id or USER_ID, PASSWORD, NEW_PASSWORD)

    async def test_a_weak_new_password_is_rejected(
        self,
        users: FakeUserRepository,
        hasher: FakePasswordHasher,
        refresh_tokens: FakeRefreshTokenRepository,
        access_revoker: AccessRevoker,
        unit_of_work: FakeUnitOfWork,
    ) -> None:
        user = await store_user(users, hasher)

        with pytest.raises(WeakPasswordError):
            await ChangePassword(
                users, refresh_tokens, hasher, access_revoker, unit_of_work
            ).execute(user.id or USER_ID, PASSWORD, "short")
