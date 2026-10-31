"""`MFA_SPEC.md` M1, M5, M6."""

from __future__ import annotations

import pytest

from src.app.domain.users.mfa import recovery, totp

RFC_SECRET = b"12345678901234567890"


@pytest.mark.parametrize(
    ("unix_seconds", "rfc_code"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
    ],
)
def test_codes_match_the_rfc_6238_vectors(unix_seconds: int, rfc_code: str) -> None:
    """The RFC's vectors are eight digits; six is the same value truncated."""
    assert totp.code_at(RFC_SECRET, totp.step_at(unix_seconds)) == rfc_code[-6:]


@pytest.mark.parametrize(("offset", "accepted"), [(-1, True), (1, True), (-2, False), (2, False)])
def test_one_step_of_drift_is_accepted_and_two_are_not(offset: int, accepted: bool) -> None:
    now = 1_700_000_000
    code = totp.code_at(RFC_SECRET, totp.step_at(now) + offset)

    found = totp.matching_step(RFC_SECRET, code, unix_seconds=now, last_step=None)

    assert (found is not None) is accepted


def test_a_code_is_refused_once_its_step_was_used() -> None:
    now = 1_700_000_000
    step = totp.step_at(now)
    code = totp.code_at(RFC_SECRET, step)

    assert totp.matching_step(RFC_SECRET, code, unix_seconds=now, last_step=step - 1) == step
    assert totp.matching_step(RFC_SECRET, code, unix_seconds=now, last_step=step) is None


def test_a_recovery_code_is_read_in_any_case_and_dash_layout() -> None:
    code = recovery.new_codes()[0]
    retyped = code.upper().replace("-", " ")

    assert recovery.is_recovery_shaped(retyped)
    assert recovery.digest(retyped) == recovery.digest(code)
    assert not recovery.is_recovery_shaped("123456")


def test_the_provisioning_uri_names_the_issuer_and_the_account() -> None:
    uri = totp.provisioning_uri(RFC_SECRET, "ops@example.com")

    assert uri.startswith("otpauth://totp/script.sh:ops@example.com?")
    assert f"secret={totp.base32(RFC_SECRET)}" in uri
    assert "issuer=script.sh" in uri
