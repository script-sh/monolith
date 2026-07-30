from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.users.errors.user_errors import WeakPasswordError

MIN_PASSWORD_BYTES = 8
MAX_PASSWORD_BYTES = 72


@dataclass(frozen=True, slots=True, repr=False)
class RawPassword(ValueObject):
    """Bounds are measured in UTF-8 bytes because bcrypt silently truncates past 72 of them."""

    value: str

    def __post_init__(self) -> None:
        if "\x00" in self.value:
            raise WeakPasswordError("A password may not contain a null byte.")
        byte_length = len(self.value.encode("utf-8"))
        if byte_length < MIN_PASSWORD_BYTES:
            raise WeakPasswordError(f"A password must be at least {MIN_PASSWORD_BYTES} bytes long.")
        if byte_length > MAX_PASSWORD_BYTES:
            raise WeakPasswordError(f"A password may not exceed {MAX_PASSWORD_BYTES} bytes.")

    def __repr__(self) -> str:
        return "RawPassword(***)"


@dataclass(frozen=True, slots=True, repr=False)
class PasswordHash(ValueObject):
    value: str

    def __post_init__(self) -> None:
        if not self.value:
            raise WeakPasswordError("A password hash may not be empty.")

    def __repr__(self) -> str:
        return "PasswordHash(***)"
