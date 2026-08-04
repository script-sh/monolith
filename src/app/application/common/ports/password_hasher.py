from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.password import PasswordHash, RawPassword


class PasswordHasher(ABC):
    @abstractmethod
    async def hash(self, password: RawPassword) -> PasswordHash: ...

    @abstractmethod
    async def verify(self, password: RawPassword, password_hash: PasswordHash) -> bool: ...

    @abstractmethod
    async def verify_dummy(self) -> None:
        """Spends the same time as a real verification, so a missing account is not
        detectable by how fast login fails."""
