from __future__ import annotations

import secrets
import string
from typing import TYPE_CHECKING, Final

from src.app.core.errors.base import ConflictError
from src.app.domain.users.identities.identity import handle_from
from src.app.domain.users.value_objects.username import Username

if TYPE_CHECKING:
    from src.app.application.users.services.username_policy import UsernamePolicy

_ALPHABET: Final = string.ascii_lowercase + string.digits
_SUFFIXED_TRIES: Final = 5
_SUFFIX_LENGTH: Final = 4
_FALLBACK_LENGTH: Final = 8


def _random(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


class HandleGenerator:
    """`OAUTH_SPEC.md` O9: the provider's handle when it is free, then with a short random suffix,
    then `user-<random>`. Every candidate goes through the one availability policy."""

    def __init__(self, usernames: UsernamePolicy) -> None:
        self._usernames = usernames

    async def generate(self, hint: str | None) -> Username:
        base = handle_from(hint)
        candidates: list[Username] = []
        if base is not None:
            candidates.append(base)
            candidates += [
                Username(f"{base.value}-{_random(_SUFFIX_LENGTH)}") for _ in range(_SUFFIXED_TRIES)
            ]
        for candidate in candidates:
            if await self._available(candidate):
                return candidate
        while True:
            fallback = Username(f"user-{_random(_FALLBACK_LENGTH)}")
            if await self._available(fallback):
                return fallback

    async def _available(self, candidate: Username) -> bool:
        try:
            await self._usernames.assert_available(candidate)
        except ConflictError:
            return False
        return True
