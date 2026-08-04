from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import update

from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    UsernameAlreadyTakenError,
)
from src.app.domain.users.value_objects.email import MAX_EMAIL_LENGTH, Email
from src.app.domain.users.value_objects.password import PasswordHash
from src.app.domain.users.value_objects.user_id import UserId
from src.app.domain.users.value_objects.username import MAX_USERNAME_LENGTH, Username
from src.app.infrastructure.persistence.sqlalchemy.models.user_model import UserModel
from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
    SqlAlchemyUserRepository,
)
from src.app.infrastructure.persistence.sqlalchemy.unit_of_work import SqlAlchemyUnitOfWork

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

REGISTERED_AT = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


def build_user(email: str = "user@example.com", username: str | None = None) -> User:
    return User.register(
        email=Email(email),
        password_hash=PasswordHash("$2b$04$hash"),
        username=Username(username) if username else None,
        registered_at=REGISTERED_AT,
    )


def id_of(user: User) -> UserId:
    assert user.id is not None
    return user.id


async def mark_deleted(session: AsyncSession, user: User) -> None:
    await session.execute(
        update(UserModel).where(UserModel.id == id_of(user).value).values(deleted_at=REGISTERED_AT)
    )
    await session.flush()


async def test_add_assigns_the_generated_id(session: AsyncSession) -> None:
    stored = await SqlAlchemyUserRepository(session).add(build_user())

    assert stored.id is not None
    assert stored.id.value > 0


async def test_a_stored_user_round_trips(session: AsyncSession) -> None:
    repository = SqlAlchemyUserRepository(session)
    stored = await repository.add(build_user(username="marat"))
    await SqlAlchemyUnitOfWork(session).commit()

    loaded = await repository.get_by_id(id_of(stored))

    assert loaded is not None
    assert loaded.email == Email("user@example.com")
    assert loaded.username == Username("marat")
    assert loaded.password_hash == PasswordHash("$2b$04$hash")
    assert loaded.email_verified_at is None


class TestSoftDelete:
    async def test_a_deleted_user_is_invisible_by_email(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        stored = await repository.add(build_user())
        await mark_deleted(session, stored)

        assert await repository.get_by_email(Email("user@example.com")) is None

    async def test_a_deleted_user_is_invisible_by_id(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        stored = await repository.add(build_user())
        await mark_deleted(session, stored)

        assert await repository.get_by_id(id_of(stored)) is None

    async def test_but_the_address_stays_taken(self, session: AsyncSession) -> None:
        """A pre-check that hid deleted rows would pass and then explode on insert."""
        repository = SqlAlchemyUserRepository(session)
        stored = await repository.add(build_user())
        await mark_deleted(session, stored)

        assert await repository.email_exists(Email("user@example.com")) is True

    async def test_and_re_registering_it_conflicts(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        stored = await repository.add(build_user())
        await mark_deleted(session, stored)

        with pytest.raises(EmailAlreadyTakenError):
            await repository.add(build_user())


class TestLookupQuirks:
    async def test_lookup_is_case_insensitive(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user(email="User@Example.COM"))

        assert await repository.get_by_email(Email("user@example.com")) is not None
        assert await repository.get_by_email(Email("USER@EXAMPLE.COM")) is not None

    async def test_surrounding_whitespace_still_matches(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user())

        assert await repository.get_by_email(Email("  user@example.com  ")) is not None

    async def test_a_missing_user_is_none_not_an_error(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)

        assert await repository.get_by_id(UserId(999_999)) is None
        assert await repository.get_by_email(Email("nobody@example.com")) is None


class TestUniqueness:
    async def test_a_duplicate_email_becomes_a_domain_conflict(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user())

        with pytest.raises(EmailAlreadyTakenError):
            await repository.add(build_user())

    async def test_a_duplicate_username_is_told_apart_from_a_duplicate_email(
        self, session: AsyncSession
    ) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user(email="first@example.com", username="marat"))

        with pytest.raises(UsernameAlreadyTakenError):
            await repository.add(build_user(email="second@example.com", username="marat"))

    async def test_several_users_may_have_no_username(self, session: AsyncSession) -> None:
        """Postgres treats NULLs as distinct in a unique index; otherwise the second
        password signup without a username would fail."""
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user(email="first@example.com"))

        stored = await repository.add(build_user(email="second@example.com"))

        assert stored.id is not None


class TestBoundaries:
    async def test_an_email_at_the_column_limit_persists(self, session: AsyncSession) -> None:
        address = f"{'a' * (MAX_EMAIL_LENGTH - len('@example.com'))}@example.com"
        assert len(address) == MAX_EMAIL_LENGTH

        stored = await SqlAlchemyUserRepository(session).add(build_user(email=address))

        assert stored.id is not None

    async def test_a_username_at_the_column_limit_persists(self, session: AsyncSession) -> None:
        stored = await SqlAlchemyUserRepository(session).add(
            build_user(username="u" * MAX_USERNAME_LENGTH)
        )

        assert stored.id is not None


async def test_a_non_utc_timestamp_returns_as_the_same_instant(session: AsyncSession) -> None:
    """Postgres stores an instant, not an offset, so equality must survive the shift."""
    registered_at = datetime(2026, 7, 25, 16, 0, tzinfo=timezone(timedelta(hours=4)))
    repository = SqlAlchemyUserRepository(session)
    stored = await repository.add(
        User.register(
            email=Email("tz@example.com"),
            password_hash=PasswordHash("$2b$04$hash"),
            registered_at=registered_at,
        )
    )
    await SqlAlchemyUnitOfWork(session).commit()
    session.expunge_all()

    loaded = await repository.get_by_id(id_of(stored))

    assert loaded is not None
    assert loaded.created_at == registered_at
    assert loaded.created_at.utcoffset() is not None


class TestUnitOfWork:
    async def test_without_a_commit_nothing_survives(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user())

        await SqlAlchemyUnitOfWork(session).rollback()

        assert await repository.get_by_email(Email("user@example.com")) is None

    async def test_a_committed_user_survives_a_later_rollback(self, session: AsyncSession) -> None:
        repository = SqlAlchemyUserRepository(session)
        await repository.add(build_user())
        unit_of_work = SqlAlchemyUnitOfWork(session)

        await unit_of_work.commit()
        await unit_of_work.rollback()

        assert await repository.get_by_email(Email("user@example.com")) is not None
