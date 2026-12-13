from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Self

from src.app.domain.shared.entity import Entity
from src.app.domain.users.errors.user_errors import UsernameAlreadyClaimedError
from src.app.domain.users.value_objects.user_id import UserId

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.email import Email
    from src.app.domain.users.value_objects.onboarding_intent import OnboardingIntent
    from src.app.domain.users.value_objects.password import PasswordHash
    from src.app.domain.users.value_objects.username import Username


@dataclass(eq=False, kw_only=True)
class User(Entity[UserId]):
    email: Email
    created_at: datetime
    updated_at: datetime
    password_hash: PasswordHash | None = None
    username: Username | None = None
    email_verified_at: datetime | None = None
    username_claimed_at: datetime | None = None
    deleted_at: datetime | None = None
    onboarding_intent: OnboardingIntent | None = None

    @classmethod
    def register(
        cls,
        *,
        email: Email,
        password_hash: PasswordHash,
        username: Username | None = None,
        registered_at: datetime | None = None,
    ) -> Self:
        """Leaves email_verified_at unset: nothing here proves the address is owned. A handle
        chosen here counts as claimed, so it can never be changed again."""
        now = registered_at or datetime.now(UTC)
        return cls(
            email=email,
            password_hash=password_hash,
            username=username,
            username_claimed_at=now if username else None,
            created_at=now,
            updated_at=now,
        )

    @classmethod
    def from_provider(
        cls, *, email: Email, username: Username, verified_at: datetime | None = None
    ) -> Self:
        """`OAUTH_SPEC.md` O6, O9: the provider proved the address; there is no password, and the
        handle was chosen by the system, so it stays claimable once."""
        now = verified_at or datetime.now(UTC)
        return cls(
            email=email,
            username=username,
            email_verified_at=now,
            created_at=now,
            updated_at=now,
        )

    @property
    def is_active(self) -> bool:
        return self.deleted_at is None

    @property
    def has_password(self) -> bool:
        return self.password_hash is not None

    @property
    def is_email_verified(self) -> bool:
        return self.email_verified_at is not None

    def verify_email(self, verified_at: datetime | None = None) -> None:
        if self.is_email_verified:
            return
        self.email_verified_at = self.updated_at = verified_at or datetime.now(UTC)

    @property
    def has_claimed_username(self) -> bool:
        return self.username_claimed_at is not None

    def claim_username(self, username: Username, claimed_at: datetime | None = None) -> None:
        """One-time only. A system-generated handle was never a public identity anyone
        linked to, so it may be replaced once; a claimed one is frozen for good."""
        if self.has_claimed_username:
            raise UsernameAlreadyClaimedError
        self.username = username
        self.username_claimed_at = self.updated_at = claimed_at or datetime.now(UTC)

    def set_onboarding_intent(
        self, intent: OnboardingIntent, set_at: datetime | None = None
    ) -> None:
        self.onboarding_intent = intent
        self.updated_at = set_at or datetime.now(UTC)

    def change_password(
        self, password_hash: PasswordHash, changed_at: datetime | None = None
    ) -> None:
        self.password_hash = password_hash
        self.updated_at = changed_at or datetime.now(UTC)

    def clear_password(self, cleared_at: datetime | None = None) -> None:
        """The account keeps signing in by emailed code or provider, and sets a password again
        through "forgot password"."""
        self.password_hash = None
        self.updated_at = cleared_at or datetime.now(UTC)

    def soft_delete(self, deleted_at: datetime | None = None) -> None:
        """Deactivation, not erasure: the row survives its grace period so the owner can
        come back, and is hard-deleted afterwards."""
        if not self.is_active:
            return
        self.deleted_at = self.updated_at = deleted_at or datetime.now(UTC)

    def reactivate(self, reactivated_at: datetime | None = None) -> None:
        if self.is_active:
            return
        self.deleted_at = None
        self.updated_at = reactivated_at or datetime.now(UTC)
