from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.onboarding_intent import OnboardingIntent


@dataclass(frozen=True, slots=True)
class UserDTO:
    id: int
    email: str
    username: str | None
    email_verified_at: datetime | None
    created_at: datetime
    has_password: bool
    username_claimed: bool
    onboarding_intent: OnboardingIntent | None = None
