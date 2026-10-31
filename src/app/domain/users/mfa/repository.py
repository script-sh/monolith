from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId


@dataclass(frozen=True, slots=True)
class MfaRecord:
    """`ciphertext` is the encrypted TOTP secret (M2); `enabled_at` None while pending (M3)."""

    user_id: UserId
    ciphertext: bytes
    enabled_at: datetime | None
    last_step: int | None

    @property
    def enabled(self) -> bool:
        return self.enabled_at is not None


class MfaRepository(ABC):
    @abstractmethod
    async def get(self, user_id: UserId) -> MfaRecord | None: ...

    @abstractmethod
    async def save_pending(self, user_id: UserId, ciphertext: bytes) -> None:
        """Replaces any pending secret. Never called once enabled."""

    @abstractmethod
    async def enable(self, user_id: UserId, at: datetime, step: int, digests: list[str]) -> None:
        """Turns it on, records the step the confirming code used, and stores the recovery
        codes."""

    @abstractmethod
    async def advance(self, user_id: UserId, step: int) -> bool:
        """Records `step` as used if it is later than the stored one, atomically. False when a
        concurrent request already spent it or a later one (M5)."""

    @abstractmethod
    async def spend_recovery_code(self, user_id: UserId, digest: str, at: datetime) -> bool:
        """Marks one unused code used; False if there is none with that digest."""

    @abstractmethod
    async def replace_recovery_codes(self, user_id: UserId, digests: list[str]) -> None: ...

    @abstractmethod
    async def recovery_codes_left(self, user_id: UserId) -> int: ...

    @abstractmethod
    async def delete(self, user_id: UserId) -> None: ...
