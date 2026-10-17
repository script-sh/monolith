from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidUserIdError


@dataclass(frozen=True, slots=True)
class UserId(ValueObject):
    value: int

    def __post_init__(self) -> None:
        if self.value <= 0:
            raise InvalidUserIdError("A user id must be a positive integer.")

    @property
    def actor_id(self) -> int:
        """Satisfies the Actor protocol of the single authorization policy. A PAT or a
        tenant-scoped actor satisfies the same protocol later, which is what keeps that
        policy the one function that changes."""
        return self.value

    def __str__(self) -> str:
        return str(self.value)
