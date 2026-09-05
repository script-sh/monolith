from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.entities.refresh_token import RefreshToken
    from src.app.domain.users.value_objects.revocation_reason import RevocationReason
    from src.app.domain.users.value_objects.token_jti import TokenJti
    from src.app.domain.users.value_objects.user_id import UserId


class RefreshTokenRepository(ABC):
    @abstractmethod
    async def add(self, token: RefreshToken) -> None: ...

    @abstractmethod
    async def get(self, jti: TokenJti) -> RefreshToken | None: ...

    @abstractmethod
    async def revoke(self, jti: TokenJti, reason: RevocationReason) -> bool:
        """Must be one conditional update returning whether *this* call revoked the row.

        The reason is required so no caller can leave it unset: refresh classifies a
        failed revocation by it, and an unset reason would read as a replay. A
        read-then-write would let two concurrent refreshes both succeed.
        """

    @abstractmethod
    async def list_active_for_user(self, user_id: UserId) -> list[RefreshToken]:
        """The user's live sessions, newest first."""

    @abstractmethod
    async def revoke_for_user(
        self, jti: TokenJti, user_id: UserId, reason: RevocationReason
    ) -> bool:
        """Ownership is part of the predicate rather than a prior read: it is the access
        check and the atomicity in one statement, and it cannot race with a rotation."""

    @abstractmethod
    async def touch(self, jti: TokenJti, used_at: datetime) -> None:
        """Records that a session was exercised, for the device list."""

    @abstractmethod
    async def delete_expired_before(self, cutoff: datetime, limit: int) -> int:
        """Removes rows too old to matter, returning how many went."""

    @abstractmethod
    async def revoke_all_for_user(self, user_id: UserId, reason: RevocationReason) -> int:
        """Returns how many tokens were revoked."""
