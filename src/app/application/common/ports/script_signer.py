from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PublicKey:
    """`key_id` as minisign prints it; `public_key` the base64 line `minisign -P` takes."""

    key_id: str
    public_key: str


class ScriptSigner(ABC):
    """`SIGNED_SCRIPTS_SPEC.md`. Called only where a version becomes servable or a job is
    dispatched (S11, S14), never to answer a request."""

    @abstractmethod
    def public_key(self) -> PublicKey | None:
        """None when signing is off (S6)."""

    @abstractmethod
    def sign(self, script: bytes, comment: str) -> str | None:
        """The `.minisig` text, or None when signing is off. `comment` is signed (S12)."""


class NoSigner(ScriptSigner):
    def public_key(self) -> PublicKey | None:
        return None

    def sign(self, script: bytes, comment: str) -> str | None:
        return None
