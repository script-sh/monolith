from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.mappers.user_mapper import to_dto
from src.app.domain.users.errors.user_errors import InvalidOnboardingIntentError, UserNotFoundError
from src.app.domain.users.value_objects.onboarding_intent import OnboardingIntent

if TYPE_CHECKING:
    from src.app.application.common.ports.unit_of_work import UnitOfWork
    from src.app.application.users.dto.user_dto import UserDTO
    from src.app.domain.users.repositories.user_repository import UserRepository
    from src.app.domain.users.value_objects.user_id import UserId


class SetOnboardingIntent:
    """Overwrites: a person may change how they mean to use the product at any time."""

    def __init__(self, users: UserRepository, unit_of_work: UnitOfWork) -> None:
        self._users = users
        self._unit_of_work = unit_of_work

    async def execute(self, user_id: UserId, intent: str) -> UserDTO:
        try:
            chosen = OnboardingIntent(intent)
        except ValueError:
            raise InvalidOnboardingIntentError from None
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise UserNotFoundError
        user.set_onboarding_intent(chosen)
        await self._users.update(user)
        await self._unit_of_work.commit()
        return to_dto(user)
