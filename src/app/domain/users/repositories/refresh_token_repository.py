from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.entities.refresh_token import RefreshToken
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId


class RefreshTokenRepository(ABC):
    @abstractmethod
    async def add(self, token: RefreshToken) -> None: ...

    @abstractmethod
    async def get(self, jti: TokenJti) -> RefreshToken | None: ...

    @abstractmethod
    async def revoke(self, jti: TokenJti) -> bool:
        """Must be one conditional update returning whether *this* call revoked the row.

        A stored token that fails to revoke was already rotated, which is the replay
        signal; a read-then-write would let two concurrent refreshes both succeed.
        """

    @abstractmethod
    async def delete_expired_before(self, cutoff: datetime, limit: int) -> int:
        """Removes rows too old to matter, returning how many went."""

    @abstractmethod
    async def revoke_all_for_user(self, user_id: UserId) -> int:
        """Returns how many tokens were revoked."""
