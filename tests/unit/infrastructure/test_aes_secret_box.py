"""`MFA_SPEC.md` M2: a database dump alone is not every second factor."""

from __future__ import annotations

import pytest

from src.app.infrastructure.security.aes_secret_box import AesSecretBox

SECRET = b"12345678901234567890"


def test_the_sealed_value_is_not_the_secret_and_opens_back() -> None:
    box = AesSecretBox(bytes(32))

    sealed = box.seal(SECRET, b"user_mfa:1")

    assert SECRET not in sealed
    assert box.open(sealed, b"user_mfa:1") == SECRET


@pytest.mark.parametrize(
    ("key", "context"), [(bytes(32), b"user_mfa:2"), (bytes(31) + b"\x01", b"user_mfa:1")]
)
def test_another_account_or_another_key_cannot_open_it(key: bytes, context: bytes) -> None:
    sealed = AesSecretBox(bytes(32)).seal(SECRET, b"user_mfa:1")

    with pytest.raises(ValueError, match="not sealed"):
        AesSecretBox(key).open(sealed, context)
