from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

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
    async def find_deactivated_by_email(self, email: Email) -> User | None:
        """Deliberately sees what every other read hides.

        The guarantee is that no soft-deleted user obtains a *session*, not that no query
        may see one: reactivation has to recognise the address in order to mail its owner.
        Never let the result influence a response - it would leak that the account exists.
        """

    @abstractmethod
    async def find_deactivated_by_id(self, user_id: UserId) -> User | None:
        """Used to restore an account, which is unreachable through the active-only reads."""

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
    async def list_purgeable(self, cutoff: datetime, limit: int) -> list[User]:
        """Deactivated longer ago than the cutoff, oldest first."""

    @abstractmethod
    async def hard_delete(self, user_id: UserId) -> None:
        """Erases the row for good; refresh tokens cascade with it."""

    @abstractmethod
    async def retire_username(self, username: Username) -> None:
        """Holds a handle after its row is gone, so a departed identity is never reissued."""

    @abstractmethod
    async def add(self, user: User) -> User:
        """Returns the user with its generated id assigned."""
