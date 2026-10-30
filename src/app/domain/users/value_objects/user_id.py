from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidUserIdError


@dataclass(frozen=True, slots=True)
class UserId(ValueObject):
    value: int

    def __post_init__(self) -> None:
        if self.value <= 0:
            raise InvalidUserIdError("A user id must be a positive integer.")

    def __str__(self) -> str:
        return str(self.value)
