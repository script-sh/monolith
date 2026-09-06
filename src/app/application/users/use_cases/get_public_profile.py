from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.domain.users.errors.user_errors import InvalidUsernameError, UserNotFoundError
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.repositories.user_repository import UserRepository


@dataclass(frozen=True, slots=True)
class PublicProfileDTO:
    """Deliberately narrow: a handle and a join date. The email and its verification state
    are the account's business, not a visitor's."""

    username: str
    joined_at: datetime


class GetPublicProfile:
    def __init__(self, users: UserRepository) -> None:
        self._users = users

    async def execute(self, username: str) -> PublicProfileDTO:
        """A malformed handle is reported as missing, not as invalid input: which strings are
        even well-formed is not something a visitor needs enumerated."""
        try:
            parsed = Username(username)
        except InvalidUsernameError as exc:
            raise UserNotFoundError from exc

        user = await self._users.get_by_username(parsed)
        if user is None or user.username is None:
            raise UserNotFoundError
        return PublicProfileDTO(username=user.username.value, joined_at=user.created_at)
