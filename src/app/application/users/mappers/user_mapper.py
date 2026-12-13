from __future__ import annotations

from typing import TYPE_CHECKING

from src.app.application.users.dto.user_dto import UserDTO

if TYPE_CHECKING:
    from src.app.domain.users.entities.user import User


def to_dto(user: User) -> UserDTO:
    if user.id is None:
        raise ValueError("An unpersisted user cannot be exposed.")
    return UserDTO(
        id=user.id.value,
        email=user.email.value,
        username=user.username.value if user.username else None,
        email_verified_at=user.email_verified_at,
        created_at=user.created_at,
        has_password=user.has_password,
        username_claimed=user.has_claimed_username,
        onboarding_intent=user.onboarding_intent,
    )
