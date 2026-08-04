from __future__ import annotations

import asyncio
import time

import bcrypt
import pytest

from src.app.domain.users.value_objects.password import (
    MAX_PASSWORD_BYTES,
    PasswordHash,
    RawPassword,
)
from src.app.infrastructure.security.password_hasher import BcryptPasswordHasher

ROUNDS = 4


@pytest.fixture
def hasher() -> BcryptPasswordHasher:
    return BcryptPasswordHasher(rounds=ROUNDS)


async def test_a_password_verifies_against_its_own_hash(hasher: BcryptPasswordHasher) -> None:
    password = RawPassword("correct-horse")

    assert await hasher.verify(password, await hasher.hash(password)) is True


async def test_a_wrong_password_does_not_verify(hasher: BcryptPasswordHasher) -> None:
    stored = await hasher.hash(RawPassword("correct-horse"))

    assert await hasher.verify(RawPassword("wrong-horse"), stored) is False


async def test_the_same_password_hashes_differently_each_time(
    hasher: BcryptPasswordHasher,
) -> None:
    """Distinct salts; equal digests would mean identical passwords are linkable."""
    password = RawPassword("correct-horse")

    first, second = await hasher.hash(password), await hasher.hash(password)

    assert first != second
    assert await hasher.verify(password, first) is True
    assert await hasher.verify(password, second) is True


async def test_it_uses_the_configured_cost(hasher: BcryptPasswordHasher) -> None:
    digest = await hasher.hash(RawPassword("correct-horse"))

    assert digest.value.split("$")[2] == f"{ROUNDS:02d}"


class TestMalformedStoredHashes:
    @pytest.mark.parametrize(
        "stored",
        [
            "not-a-bcrypt-hash",
            "$2b$04$too-short",
            "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQ$hash",
            "$2b$99$" + "a" * 53,
            "x",
        ],
    )
    async def test_they_fail_rather_than_raise(
        self, hasher: BcryptPasswordHasher, stored: str
    ) -> None:
        """A corrupt or foreign-format row must be a failed login, never a 500."""
        assert await hasher.verify(RawPassword("correct-horse"), PasswordHash(stored)) is False


class TestByteBoundary:
    async def test_a_password_at_the_limit_still_verifies(
        self, hasher: BcryptPasswordHasher
    ) -> None:
        password = RawPassword("a" * MAX_PASSWORD_BYTES)

        assert await hasher.verify(password, await hasher.hash(password)) is True

    async def test_multibyte_characters_are_fully_significant_within_the_limit(
        self, hasher: BcryptPasswordHasher
    ) -> None:
        """36 two-byte characters is exactly 72 bytes, the most bcrypt will read."""
        password = RawPassword("é" * 36)
        assert len(password.value.encode()) == MAX_PASSWORD_BYTES

        stored = await hasher.hash(password)

        assert await hasher.verify(password, stored) is True
        assert await hasher.verify(RawPassword("é" * 35), stored) is False

    def test_bcrypt_itself_rejects_anything_longer(self) -> None:
        """Why RawPassword caps at 72 bytes: bcrypt 5 raises rather than truncating, so an
        unguarded long password would surface as a 500 instead of a validation error."""
        with pytest.raises(ValueError, match="72 bytes"):
            bcrypt.hashpw(b"a" * (MAX_PASSWORD_BYTES + 1), bcrypt.gensalt(ROUNDS))

    async def test_an_over_long_password_reaching_verify_fails_closed(
        self, hasher: BcryptPasswordHasher
    ) -> None:
        """RawPassword makes this unreachable, but bcrypt raises on long input at verify
        time too, so the adapter must not turn that into a 500."""
        stored = await hasher.hash(RawPassword("a" * MAX_PASSWORD_BYTES))
        over_long = RawPassword.__new__(RawPassword)
        object.__setattr__(over_long, "value", "a" * (MAX_PASSWORD_BYTES + 1))

        assert await hasher.verify(over_long, stored) is False


class TestVerifyDummy:
    async def test_it_costs_about_as_much_as_a_real_verification(
        self, hasher: BcryptPasswordHasher
    ) -> None:
        """The point of the dummy: an unknown email must not fail faster than a wrong
        password, or timing reveals which accounts exist."""
        stored = await hasher.hash(RawPassword("correct-horse"))

        real_start = time.perf_counter()
        await hasher.verify(RawPassword("wrong-horse"), stored)
        real_elapsed = time.perf_counter() - real_start

        dummy_start = time.perf_counter()
        await hasher.verify_dummy()
        dummy_elapsed = time.perf_counter() - dummy_start

        assert dummy_elapsed > real_elapsed / 10

    async def test_it_can_be_called_repeatedly(self, hasher: BcryptPasswordHasher) -> None:
        await hasher.verify_dummy()
        await hasher.verify_dummy()


async def test_hashing_does_not_block_the_event_loop() -> None:
    """A ticker running alongside must keep advancing; in-coroutine bcrypt would freeze it."""
    hasher = BcryptPasswordHasher(rounds=10)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.001)
            ticks += 1

    counting = asyncio.create_task(ticker())
    await hasher.hash(RawPassword("correct-horse"))
    counting.cancel()

    assert ticks > 1
