"""Sign-in identities at a provider (`OAUTH_SPEC.md`)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from src.app.domain.users.errors.user_errors import InvalidUsernameError
from src.app.domain.users.value_objects.username import MAX_USERNAME_LENGTH, Username

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId


class Provider(StrEnum):
    GITHUB = "github"
    GOOGLE = "google"


@dataclass(frozen=True, slots=True)
class ProviderProfile:
    """What a provider asserts. `subject` is stable for the life of the provider account; the
    email and the handle are not, which is why nothing is keyed on them (O5)."""

    subject: str
    email: str | None
    email_verified: bool
    login: str | None


@dataclass(frozen=True, slots=True)
class LinkedIdentity:
    user_id: UserId
    provider: Provider
    subject: str
    login: str | None
    created_at: datetime


class IdentityRepository(ABC):
    @abstractmethod
    async def owner(self, provider: Provider, subject: str) -> UserId | None: ...

    @abstractmethod
    async def for_user(self, user_id: UserId) -> list[LinkedIdentity]: ...

    @abstractmethod
    async def add(self, identity: LinkedIdentity) -> None:
        """Raises `IdentityTakenError` or `ProviderAlreadyLinkedError` when a concurrent link
        won the unique constraint."""

    @abstractmethod
    async def remove(self, user_id: UserId, provider: Provider) -> bool: ...

    @abstractmethod
    async def remove_all(self, user_id: UserId) -> int: ...


_SEPARATORS: Final = re.compile(r"[^a-z0-9]+")
_ROOM_FOR_SUFFIX: Final = 5


def handle_from(name: str | None) -> Username | None:
    """A provider's handle made into one of ours, or None when nothing usable is left. Every
    character outside `[a-z0-9]` becomes one hyphen, so `John.Smith_` is `john-smith`; it leaves
    room for the suffix a taken handle gets (O9)."""
    if not name:
        return None
    folded = _SEPARATORS.sub("-", name.casefold()).strip("-")
    trimmed = folded[: MAX_USERNAME_LENGTH - _ROOM_FOR_SUFFIX].strip("-")
    try:
        return Username(trimmed)
    except InvalidUsernameError:
        return None
