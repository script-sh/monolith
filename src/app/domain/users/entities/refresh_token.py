from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Self

from src.app.domain.users.value_objects.token_jti import TokenJti

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.revocation_reason import RevocationReason
    from src.app.domain.users.value_objects.user_id import UserId


@dataclass(kw_only=True)
class RefreshToken:
    """Not an Entity: the jti is generated before insert, so this identity is never absent."""

    jti: TokenJti
    user_id: UserId
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    revoked_reason: RevocationReason | None = None
    # Recorded so a session can be recognised in a device list, and nothing else: a UA
    # string and an address are the only handles a user has on "which one is my phone".
    user_agent: str | None = None
    created_ip: str | None = None
    last_used_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.expires_at <= self.issued_at:
            raise ValueError("A refresh token must expire after it was issued.")

    @classmethod
    def issue(
        cls,
        *,
        user_id: UserId,
        ttl_seconds: int,
        jti: TokenJti | None = None,
        issued_at: datetime | None = None,
        user_agent: str | None = None,
        created_ip: str | None = None,
    ) -> Self:
        now = issued_at or datetime.now(UTC)
        return cls(
            jti=jti or TokenJti.generate(),
            user_id=user_id,
            issued_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
            user_agent=user_agent,
            created_ip=created_ip,
            last_used_at=now,
        )

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    def is_expired(self, as_of: datetime | None = None) -> bool:
        return (as_of or datetime.now(UTC)) >= self.expires_at

    def is_active(self, as_of: datetime | None = None) -> bool:
        return not self.is_revoked and not self.is_expired(as_of)

    def revoke(self, reason: RevocationReason, revoked_at: datetime | None = None) -> None:
        if self.is_revoked:
            return
        self.revoked_at = revoked_at or datetime.now(UTC)
        self.revoked_reason = reason
