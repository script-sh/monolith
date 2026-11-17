from __future__ import annotations

from typing import TYPE_CHECKING, Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if TYPE_CHECKING:
    import uuid

NONCE_BYTES: Final = 12
VERSION: Final = b"\x01"
CONTEXT_PREFIX: Final = b"assistant_key:"


class UnsealError(Exception):
    pass


def context_of(operator_id: uuid.UUID) -> bytes:
    return CONTEXT_PREFIX + operator_id.bytes


def seal(key_hex: str, operator_id: uuid.UUID, secret: str, nonce: bytes) -> bytes:
    box = AESGCM(bytes.fromhex(key_hex))
    return VERSION + nonce + box.encrypt(nonce, secret.encode(), context_of(operator_id))


def unseal(key_hex: str, operator_id: uuid.UUID, sealed: bytes) -> str:
    if sealed[:1] != VERSION:
        raise UnsealError
    nonce, body = sealed[1 : 1 + NONCE_BYTES], sealed[1 + NONCE_BYTES :]
    try:
        return AESGCM(bytes.fromhex(key_hex)).decrypt(nonce, body, context_of(operator_id)).decode()
    except InvalidTag, ValueError:
        raise UnsealError from None
