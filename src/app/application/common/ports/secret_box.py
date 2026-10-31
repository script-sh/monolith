from __future__ import annotations

from abc import ABC, abstractmethod


class SecretBoxUnavailableError(Exception):
    """No key is configured: nothing can be sealed or opened (`MFA_SPEC.md` M2)."""


class SecretBox(ABC):
    """Authenticated encryption of small secrets. `context` is bound into the ciphertext, so a
    sealed value copied onto another row does not open there."""

    @abstractmethod
    def seal(self, plaintext: bytes, context: bytes) -> bytes: ...

    @abstractmethod
    def open(self, sealed: bytes, context: bytes) -> bytes:
        """Raises `ValueError` for a value that was not sealed with this key and context."""


class NoSecretBox(SecretBox):
    def seal(self, plaintext: bytes, context: bytes) -> bytes:
        raise SecretBoxUnavailableError

    def open(self, sealed: bytes, context: bytes) -> bytes:
        raise SecretBoxUnavailableError
