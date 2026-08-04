from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Final

import bcrypt

from src.app.application.common.ports.password_hasher import PasswordHasher
from src.app.domain.users.value_objects.password import PasswordHash

if TYPE_CHECKING:
    from src.app.domain.users.value_objects.password import RawPassword

_DUMMY_PASSWORD: Final = b"a-password-that-belongs-to-nobody"


class BcryptPasswordHasher(PasswordHasher):
    """Every bcrypt call runs in a worker thread: at cost 12 it blocks for roughly
    250 ms, which would stall the event loop for all concurrent requests."""

    def __init__(self, rounds: int) -> None:
        self._rounds = rounds
        self._dummy_hash = bcrypt.hashpw(_DUMMY_PASSWORD, bcrypt.gensalt(rounds))

    async def hash(self, password: RawPassword) -> PasswordHash:
        digest = await asyncio.to_thread(
            bcrypt.hashpw, password.value.encode(), bcrypt.gensalt(self._rounds)
        )
        return PasswordHash(digest.decode())

    async def verify(self, password: RawPassword, password_hash: PasswordHash) -> bool:
        return await asyncio.to_thread(self._checkpw, password.value, password_hash.value)

    async def verify_dummy(self) -> None:
        await asyncio.to_thread(bcrypt.checkpw, _DUMMY_PASSWORD, self._dummy_hash)

    @staticmethod
    def _checkpw(password: str, password_hash: str) -> bool:
        try:
            return bcrypt.checkpw(password.encode(), password_hash.encode())
        except ValueError:
            # A stored hash that bcrypt cannot parse is a failed login, not a crash.
            return False
