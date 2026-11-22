"""Stored script signatures (`SIGNED_SCRIPTS_SPEC.md` S11): written once, when a version becomes
servable, and never on request."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

from src.app.core.errors.base import ConflictError

if TYPE_CHECKING:
    from src.app.domain.playbooks.value_objects.identifiers import VersionId


class VersionSignedError(ConflictError):
    code = "version_signed"

    def __init__(self) -> None:
        super().__init__("This version is already signed and served; it can no longer be rejected.")


@dataclass(frozen=True, slots=True)
class StoredSignature:
    key_id: str
    signature: str


class VersionSignatureRepository(ABC):
    """No update and no delete, on purpose: a signature that was served cannot be withdrawn."""

    @abstractmethod
    async def add(self, version_id: VersionId, key_id: str, signature: str) -> None:
        """`ON CONFLICT (version_id) DO NOTHING`: two transitions racing write one row."""

    @abstractmethod
    async def get(self, version_id: VersionId) -> StoredSignature | None: ...

    @abstractmethod
    async def servable_unsigned(self, after: VersionId | None, limit: int) -> list[VersionId]:
        """Compiled, not revoked, with no pending or rejected approval and no signature, in id
        order after `after`."""
