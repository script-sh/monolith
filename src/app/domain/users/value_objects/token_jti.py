from dataclasses import dataclass
from typing import Self
from uuid import UUID, uuid4

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import InvalidRefreshTokenError


@dataclass(frozen=True, slots=True)
class TokenJti(ValueObject):
    value: UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid4())

    @classmethod
    def parse(cls, raw: str) -> Self:
        """The jti arrives as a claim string, so a malformed one must be a 401 rather than a 500."""
        try:
            return cls(UUID(raw))
        except ValueError as exc:
            raise InvalidRefreshTokenError from exc

    def __str__(self) -> str:
        return str(self.value)
