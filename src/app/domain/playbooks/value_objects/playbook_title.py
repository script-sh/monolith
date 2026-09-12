from dataclasses import dataclass

from src.app.domain.playbooks.errors.playbook_errors import InvalidPlaybookTitleError
from src.app.domain.shared.value_object import ValueObject

MAX_TITLE_LENGTH = 200

_CONTROL = frozenset(chr(code) for code in [*range(0x00, 0x20), *range(0x7F, 0xA0)])


@dataclass(frozen=True, slots=True)
class PlaybookTitle(ValueObject):
    """Stripped, unlike a script: a title is a label rather than content, nothing hashes it,
    and surrounding whitespace in one is a typo rather than meaning."""

    value: str

    def __post_init__(self) -> None:
        stripped = self.value.strip()
        if not stripped:
            raise InvalidPlaybookTitleError("A title is required.")
        if len(stripped) > MAX_TITLE_LENGTH:
            raise InvalidPlaybookTitleError(
                f"A title may not exceed {MAX_TITLE_LENGTH} characters."
            )
        if "\x00" in stripped or _CONTROL.intersection(stripped):
            raise InvalidPlaybookTitleError("A title may not contain control characters.")
        object.__setattr__(self, "value", stripped)

    def __str__(self) -> str:
        return self.value
