import re
from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidUsernameError

MIN_USERNAME_LENGTH = 3
MAX_USERNAME_LENGTH = 50

_ALLOWED_PATTERN = re.compile(rf"^[a-z0-9_-]{{{MIN_USERNAME_LENGTH},{MAX_USERNAME_LENGTH}}}$")


@dataclass(frozen=True, slots=True)
class Username(ValueObject):
    value: str

    def __post_init__(self) -> None:
        normalized = self.value.strip().casefold()
        if not _ALLOWED_PATTERN.match(normalized):
            raise InvalidUsernameError(
                f"A username must be {MIN_USERNAME_LENGTH}-{MAX_USERNAME_LENGTH} characters "
                "using only lowercase letters, digits, underscores and hyphens."
            )
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value
