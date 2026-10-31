from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PublicKey:
    """`key_id` as minisign prints it; `public_key` the base64 line `minisign -P` takes."""

    key_id: str
    public_key: str


class ScriptSigner(ABC):
    """`SIGNED_SCRIPTS_SPEC.md`. Deterministic: the same script and comment always give the same
    signature, which is why nothing is stored (S3)."""

    @abstractmethod
    def public_key(self) -> PublicKey | None:
        """None when signing is off (S6)."""

    @abstractmethod
    def sign(self, script: bytes, comment: str) -> str | None:
        """The `.minisig` text, or None when signing is off. `comment` is signed (S4)."""


class NoSigner(ScriptSigner):
    def public_key(self) -> PublicKey | None:
        return None

    def sign(self, script: bytes, comment: str) -> str | None:
        return None
