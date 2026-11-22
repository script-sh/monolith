from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.entities.api_token import ApiToken
    from src.app.domain.users.value_objects.user_id import UserId


class ApiTokenRepository(ABC):
    @abstractmethod
    async def add(self, token: ApiToken) -> ApiToken: ...

    @abstractmethod
    async def list_for(self, user_id: UserId) -> list[ApiToken]:
        """Newest first, revoked ones included - the list is the record of what existed."""

    @abstractmethod
    async def count_active(self, user_id: UserId) -> int: ...

    @abstractmethod
    async def revoke(self, user_id: UserId, token_id: int, at: datetime) -> bool:
        """Conditional on the owner and on not being revoked already; False otherwise."""

    @abstractmethod
    async def revoke_all(self, user_id: UserId, at: datetime) -> int:
        """Every active token of the account; how many there were."""

    @abstractmethod
    async def find_active(self, token_hash: str) -> ApiToken | None:
        """An active token whose owner's account is not deactivated, else None (T5)."""
