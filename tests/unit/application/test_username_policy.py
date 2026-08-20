from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from src.app.domain.users.entities.user import User
from src.app.domain.users.errors.user_errors import (
    UsernameAlreadyTakenError,
    UsernameRetiredError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from src.app.application.users.services.username_policy import UsernamePolicy
    from tests.unit.application.fakes import FakeUserRepository

NOW = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


async def store(users: FakeUserRepository, username: str, email: str = "a@b.co") -> None:
    await users.add(
        User(
            email=Email(email),
            username=Username(username),
            created_at=NOW,
            updated_at=NOW,
        )
    )


async def test_an_unused_handle_is_available(usernames: UsernamePolicy) -> None:
    await usernames.assert_available(Username("marat"))


async def test_a_taken_handle_is_refused(
    usernames: UsernamePolicy, users: FakeUserRepository
) -> None:
    await store(users, "marat")

    with pytest.raises(UsernameAlreadyTakenError):
        await usernames.assert_available(Username("marat"))


async def test_a_retired_handle_is_refused(
    usernames: UsernamePolicy, users: FakeUserRepository
) -> None:
    """Nobody inherits a departed account's identity, along with every link to it."""
    users.retired.add("marat")

    with pytest.raises(UsernameRetiredError):
        await usernames.assert_available(Username("marat"))


async def test_a_look_alike_of_a_live_handle_is_refused(
    usernames: UsernamePolicy, users: FakeUserRepository
) -> None:
    await store(users, "paypal")

    with pytest.raises(UsernameAlreadyTakenError):
        await usernames.assert_available(Username("paypa1"))


async def test_a_look_alike_of_a_retired_handle_is_refused(
    usernames: UsernamePolicy, users: FakeUserRepository
) -> None:
    users.retired_skeletons.add(Username("paypal").skeleton)

    with pytest.raises(UsernameAlreadyTakenError):
        await usernames.assert_available(Username("paypa1"))


async def test_a_look_alike_is_reported_as_taken_not_as_a_look_alike(
    usernames: UsernamePolicy, users: FakeUserRepository
) -> None:
    """Naming the collision would tell a squatter which handle to imitate next."""
    await store(users, "paypal")

    with pytest.raises(UsernameAlreadyTakenError) as exc_info:
        await usernames.assert_available(Username("paypa1"))

    assert "paypal" not in exc_info.value.message
