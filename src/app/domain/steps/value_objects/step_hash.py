import re
from dataclasses import dataclass

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.steps.errors.step_errors import InvalidStepHashError

_HEX_DIGEST = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class StepHash(ValueObject):
    """The identity of a step: 64 lowercase hex characters of sha256 over its canonical form."""

    value: str

    def __post_init__(self) -> None:
        if not _HEX_DIGEST.match(self.value):
            raise InvalidStepHashError("A step hash is 64 lowercase hexadecimal characters.")

    def __str__(self) -> str:
        return self.value
