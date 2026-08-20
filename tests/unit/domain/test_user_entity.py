from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import UsernameAlreadyClaimedError
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.users.value_objects.username import Username

REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 7, 26, 12, 0, tzinfo=UTC)


def make_user(
    *,
    email: Email = Email("user@example.com"),
    password_hash: PasswordHash = PasswordHash("$2b$04$hash"),
    username: Username | None = None,
    registered_at: datetime = REGISTERED_AT,
) -> User:
    return User.register(
        email=email,
        password_hash=password_hash,
        username=username,
        registered_at=registered_at,
    )


class TestRegister:
    def test_it_stamps_both_timestamps(self) -> None:
        user = make_user()

        assert user.created_at == REGISTERED_AT
        assert user.updated_at == REGISTERED_AT

    def test_a_new_user_is_active_with_a_password(self) -> None:
        user = make_user()

        assert user.is_active
        assert user.has_password
        assert user.id is None

    def test_a_password_signup_is_not_email_verified(self) -> None:
        assert make_user().is_email_verified is False
        assert make_user().email_verified_at is None

    def test_a_username_is_optional(self) -> None:
        assert make_user().username is None
        assert make_user(username=Username("marat")).username == Username("marat")


class TestVerifyEmail:
    def test_it_stamps_the_verification_time(self) -> None:
        user = make_user()

        user.verify_email(LATER)

        assert user.is_email_verified
        assert user.email_verified_at == LATER
        assert user.updated_at == LATER

    def test_it_keeps_the_first_verification(self) -> None:
        user = make_user()
        user.verify_email(REGISTERED_AT)

        user.verify_email(LATER)

        assert user.email_verified_at == REGISTERED_AT


class TestSoftDelete:
    def test_a_deleted_user_is_not_active(self) -> None:
        user = make_user()

        user.soft_delete(LATER)

        assert user.is_active is False
        assert user.deleted_at == LATER

    def test_it_keeps_the_first_deletion(self) -> None:
        user = make_user()
        user.soft_delete(REGISTERED_AT)

        user.soft_delete(LATER)

        assert user.deleted_at == REGISTERED_AT


class TestChangePassword:
    def test_it_replaces_the_hash_and_touches_updated_at(self) -> None:
        user = make_user()

        user.change_password(PasswordHash("$2b$04$other"), LATER)

        assert user.password_hash == PasswordHash("$2b$04$other")
        assert user.updated_at == LATER


class TestIdentity:
    def test_persisted_users_with_the_same_id_are_equal(self) -> None:
        one = make_user()
        another = make_user(email=Email("other@example.com"))
        one.id = another.id = UserId(1)

        assert one == another
        assert len({one, another}) == 1

    def test_different_ids_are_not_equal(self) -> None:
        one, another = make_user(), make_user()
        one.id, another.id = UserId(1), UserId(2)

        assert one != another

    def test_unpersisted_users_are_only_equal_to_themselves(self) -> None:
        one, another = make_user(), make_user()

        assert one == one
        assert one != another
        assert len({one, another}) == 2


class TestUsernameClaim:
    def test_a_handle_chosen_at_registration_counts_as_claimed(self) -> None:
        user = User.register(
            email=Email("a@b.co"),
            password_hash=PasswordHash("x"),
            username=Username("marat"),
        )

        assert user.has_claimed_username

    def test_a_generated_handle_may_be_claimed_once(self) -> None:
        """An account created without a chosen handle - OAuth, later - gets one exactly once."""
        user = User.register(email=Email("a@b.co"), password_hash=PasswordHash("x"))
        assert not user.has_claimed_username

        user.claim_username(Username("marat"))

        assert user.username == Username("marat")
        assert user.has_claimed_username

    def test_a_claimed_handle_is_permanent(self) -> None:
        user = User.register(
            email=Email("a@b.co"),
            password_hash=PasswordHash("x"),
            username=Username("marat"),
        )

        with pytest.raises(UsernameAlreadyClaimedError):
            user.claim_username(Username("someone-else"))

        assert user.username == Username("marat")
