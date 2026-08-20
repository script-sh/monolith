from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.domain.users.errors.user_errors import (
    UsernameAlreadyTakenError,
    UsernameRetiredError,
)

if TYPE_CHECKING:
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.username import Username


class UsernamePolicy:
    """The one place a handle is judged available.

    Availability spans three things no single constraint can express: the live users, the
    handles retired with purged accounts, and anything that merely looks like either.
    """

    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def assert_available(self, username: Username) -> None:
        if await self._users.username_exists(username):
            raise UsernameAlreadyTakenError
        if await self._users.username_retired(username):
            raise UsernameRetiredError
        if await self._users.confusable_exists(username):
            # Reported as taken rather than as a look-alike: naming the collision would
            # tell a squatter which handle to imitate next.
            raise UsernameAlreadyTakenError
