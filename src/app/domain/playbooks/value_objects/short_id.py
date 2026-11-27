"""The short id beside each uuid: `/r/<short>` and `scriptsh run <short>`.

Eight characters of base62 is about 47.6 bits drawn from the operating system's CSPRNG - not
guessable at any rate `/pull`'s throttle allows, and short enough to read aloud. Playbooks and
versions share one namespace, so a short id names exactly one thing; the issuer checks both
tables before handing one out.
"""

import secrets
import string
from dataclasses import dataclass
from typing import Final, Self

from src.app.domain.shared.value_object import ValueObject

ALPHABET: Final = string.digits + string.ascii_uppercase + string.ascii_lowercase
LENGTH: Final = 8


@dataclass(frozen=True, slots=True)
class ShortId(ValueObject):
    value: str

    def __post_init__(self) -> None:
        if not self.is_well_formed(self.value):
            raise ValueError("a short id is 8 characters of [0-9A-Za-z]")

    @staticmethod
    def is_well_formed(raw: str) -> bool:
        return len(raw) == LENGTH and all(char in ALPHABET for char in raw)

    @classmethod
    def parse(cls, raw: str) -> Self | None:
        return cls(raw) if cls.is_well_formed(raw) else None

    @classmethod
    def random(cls) -> Self:
        return cls("".join(secrets.choice(ALPHABET) for _ in range(LENGTH)))

    def __str__(self) -> str:
        return self.value
