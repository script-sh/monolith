import re
from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidEmailError

MAX_EMAIL_LENGTH = 70

_STRUCTURE_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True, slots=True)
class Email(ValueObject):
    """Structural check only; strict RFC validation belongs at the API boundary."""

    value: str

    def __post_init__(self) -> None:
        # Lowercased whole, not just the domain, so login is case-insensitive.
        normalized = self.value.strip().lower()
        if not normalized:
            raise InvalidEmailError("An email address is required.")
        if len(normalized) > MAX_EMAIL_LENGTH:
            raise InvalidEmailError(
                f"An email address may not exceed {MAX_EMAIL_LENGTH} characters."
            )
        if not _STRUCTURE_PATTERN.match(normalized):
            raise InvalidEmailError("This is not a valid email address.")
        object.__setattr__(self, "value", normalized)

    def __str__(self) -> str:
        return self.value
