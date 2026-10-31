"""Recovery codes (`MFA_SPEC.md` M6): 80 random bits each, so a stored SHA-256 is safe."""

from __future__ import annotations

import hashlib
import secrets
from base64 import b32encode
from typing import Final

COUNT: Final = 10
_BYTES: Final = 10
_GROUP: Final = 4


def new_codes() -> list[str]:
    return [_format(b32encode(secrets.token_bytes(_BYTES)).decode().lower()) for _ in range(COUNT)]


def _format(raw: str) -> str:
    return "-".join(raw[index : index + _GROUP] for index in range(0, len(raw), _GROUP))


def normalized(code: str) -> str:
    return "".join(character for character in code.lower() if character.isalnum())


def digest(code: str) -> str:
    return hashlib.sha256(normalized(code).encode()).hexdigest()


def is_recovery_shaped(code: str) -> bool:
    return len(normalized(code)) == _BYTES * 8 // 5
