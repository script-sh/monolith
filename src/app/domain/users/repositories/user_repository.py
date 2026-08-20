from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.users.entities.user import User
    from src.app.domain.users.value_objects.email import Email
    from src.app.domain.users.value_objects.user_id import UserId
    from src.app.domain.users.value_objects.username import Username


class UserRepository(ABC):
    """Every read must exclude soft-deleted rows, so a deleted user cannot authenticate."""

    @abstractmethod
    async def get_by_id(self, user_id: UserId) -> User | None: ...

    @abstractmethod
    async def get_by_email(self, email: Email) -> User | None: ...

    @abstractmethod
    async def email_exists(self, email: Email) -> bool: ...

    @abstractmethod
    async def username_exists(self, username: Username) -> bool: ...

    @abstractmethod
    async def username_retired(self, username: Username) -> bool:
        """A handle whose account was purged is never reissued, so availability spans two
        tables and no single constraint can express it."""

    @abstractmethod
    async def confusable_exists(self, username: Username) -> bool:
        """True when an existing or retired handle merely looks like this one."""

    @abstractmethod
    async def get_by_username(self, username: Username) -> User | None: ...

    @abstractmethod
    async def update(self, user: User) -> None:
        """Persists a mutated entity. Required because a repository returns a detached
        object, not a tracked row, so changing it has no effect on its own."""

    @abstractmethod
    async def add(self, user: User) -> User:
        """Returns the user with its generated id assigned."""
