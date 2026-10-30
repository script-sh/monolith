"""A personal access token: a secret that says who is pulling (`ACCESS_TOKENS_SPEC.md`).

Only its sha256 is stored. Unlike a six-digit code, 32 random bytes cannot be recovered from their
hash, so a keyed hash would buy nothing (T2).
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from datetime import datetime

    from src.app.domain.users.value_objects.user_id import UserId

TOKEN_PREFIX: Final = "sspat_"
DISPLAY_LENGTH: Final = 12
MAX_ACTIVE_TOKENS: Final = 20


def new_secret() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def looks_like_a_token(value: str) -> bool:
    return value.startswith(TOKEN_PREFIX) and 30 <= len(value) <= 100


@dataclass(frozen=True, slots=True)
class ApiToken:
    user_id: UserId
    name: str
    prefix: str
    token_hash: str
    id: int | None = None
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
