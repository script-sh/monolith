from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.mappers.user_mapper import to_dto
from src.app.domain.users.errors.user_errors import UserNotFoundError

if TYPE_CHECKING:
    from src.app.application.users.dto.user_dto import UserDTO
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId


class GetUser:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(self, user_id: UserId) -> UserDTO:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFoundError
        return to_dto(user)
