"""Who a workspace is and what a member may be (`WORKSPACES_SPEC.md` K1, K2)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Self

from src.app.domain.shared.value_object import ValueObject
from src.app.domain.workspaces.errors import InvalidWorkspaceNameError

MAX_NAME_LENGTH: Final = 64


@dataclass(frozen=True, slots=True)
class WorkspaceId(ValueObject):
    """v4: it appears in URLs and nothing sweeps workspaces in id order."""

    value: uuid.UUID

    @classmethod
    def generate(cls) -> Self:
        return cls(uuid.uuid4())

    def __str__(self) -> str:
        return str(self.value)


class WorkspaceKind(StrEnum):
    PERSONAL = "personal"
    ORGANIZATION = "organization"


class Role(StrEnum):
    """Ordered: each role holds everything the ones below it hold."""

    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"
    OWNER = "owner"

    @property
    def rank(self) -> int:
        return _RANKS[self]

    def at_least(self, other: Role) -> bool:
        return self.rank >= other.rank


_RANKS: Final = {Role.VIEWER: 0, Role.EDITOR: 1, Role.ADMIN: 2, Role.OWNER: 3}

INVITABLE_ROLES: Final = frozenset({Role.VIEWER, Role.EDITOR, Role.ADMIN})


@dataclass(frozen=True, slots=True)
class WorkspaceName(ValueObject):
    value: str

    def __post_init__(self) -> None:
        if self.value != self.value.strip():
            raise InvalidWorkspaceNameError("A name may not start or end with whitespace.")
        if not 1 <= len(self.value) <= MAX_NAME_LENGTH:
            raise InvalidWorkspaceNameError(
                f"A name must be between 1 and {MAX_NAME_LENGTH} characters."
            )
        if any(not character.isprintable() for character in self.value):
            raise InvalidWorkspaceNameError("A name may not contain control characters.")

    @classmethod
    def parse(cls, raw: str) -> Self:
        return cls(raw.strip())
