from __future__ import annotations

import pytest

from src.app.domain.users.errors.user_errors import (
    InvalidEmailError,
    InvalidUserIdError,
    WeakPasswordError,
)
from src.app.domain.users.value_objects.email import Email
from src.app.domain.users.value_objects.password import PasswordHash, RawPassword
from src.app.domain.users.value_objects.user_id import UserId


class TestEmail:
    @pytest.mark.parametrize(
        ("given", "expected"),
        [
            ("User@Example.COM", "user@example.com"),
            ("  user@example.com  ", "user@example.com"),
        ],
    )
    def test_it_normalizes(self, given: str, expected: str) -> None:
        assert Email(given).value == expected

    @pytest.mark.parametrize("given", ["", "no-at-sign", "user@example", "a b@example.com"])
    def test_it_rejects_malformed_addresses(self, given: str) -> None:
        with pytest.raises(InvalidEmailError):
            Email(given)

    def test_it_rejects_addresses_the_column_cannot_hold(self) -> None:
        too_long = f"{'a' * 60}@example.com"

        assert len(too_long) > 70
        with pytest.raises(InvalidEmailError):
            Email(too_long)


class TestRawPassword:
    @pytest.mark.parametrize("length", [8, 72])
    def test_it_accepts_the_boundaries(self, length: int) -> None:
        assert RawPassword("a" * length).value == "a" * length

    @pytest.mark.parametrize("length", [7, 73])
    def test_it_rejects_outside_the_boundaries(self, length: int) -> None:
        with pytest.raises(WeakPasswordError):
            RawPassword("a" * length)

    def test_the_limit_is_bytes_not_characters(self) -> None:
        """37 two-byte characters is 37 characters but 74 bytes, which bcrypt refuses."""
        passphrase = "é" * 37

        assert len(passphrase) < 72
        assert len(passphrase.encode()) == 74
        with pytest.raises(WeakPasswordError):
            RawPassword(passphrase)

    def test_a_multibyte_password_within_the_byte_limit_is_accepted(self) -> None:
        passphrase = "é" * 36

        assert len(passphrase.encode()) == 72
        assert RawPassword(passphrase).value == passphrase

    def test_it_rejects_a_null_byte(self) -> None:
        with pytest.raises(WeakPasswordError):
            RawPassword("pass\x00word")

    def test_it_does_not_leak_the_value(self) -> None:
        secret = "correct-horse-battery"

        password = RawPassword(secret)

        assert secret not in repr(password)
        assert secret not in str(password)
        assert secret not in f"{password}"


class TestPasswordHash:
    def test_it_rejects_an_empty_hash(self) -> None:
        with pytest.raises(WeakPasswordError):
            PasswordHash("")

    def test_it_does_not_leak_the_value(self) -> None:
        digest = "$2b$04$abcdefghijklmnopqrstuv"

        assert digest not in repr(PasswordHash(digest))


class TestUserId:
    @pytest.mark.parametrize("given", [0])
    def test_it_rejects_non_positive_ids(self, given: int) -> None:
        with pytest.raises(InvalidUserIdError):
            UserId(given)
