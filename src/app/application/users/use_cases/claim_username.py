from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.mappers.user_mapper import to_dto
from src.app.domain.users.errors.user_errors import (
    UsernameAlreadyClaimedError,
    UserNotFoundError,
)
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.user_dto import UserDTO
    from src.app.application.users.services.username_policy import UsernamePolicy
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId


class ClaimUsername:
    """`AUTH_HARDENING.md` D21: a generated handle may be replaced once, by any available one or
    by itself, which keeps it."""

    def __init__(
        self, users: UserRepository, usernames: UsernamePolicy, unit_of_work: UnitOfWork
    ) -> None:
        self._users = users
        self._usernames = usernames
        self._unit_of_work = unit_of_work

    async def execute(self, user_id: UserId, username: str) -> UserDTO:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFoundError
        if user.has_claimed_username:
            raise UsernameAlreadyClaimedError
        chosen = Username(username)
        if chosen != user.username:
            await self._usernames.assert_available(chosen)
        user.claim_username(chosen)
        await self._users.update(user)
        await self._unit_of_work.commit()
        return to_dto(user)
