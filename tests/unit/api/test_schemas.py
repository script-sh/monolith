"""Boundary validation at the API edge, before anything reaches a use case."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.app.domain.users.value_objects.password import MAX_PASSWORD_BYTES, MIN_PASSWORD_BYTES
from src.app.presentation.api.v1.schemas.auth_schemas import AccessTokenResponse, RefreshRequest
from src.app.presentation.api.v1.schemas.user_schemas import LoginRequest, RegisterRequest

VALID = {"email": "user@example.com", "password": "correct-horse"}


class TestRegisterRequest:
    @pytest.mark.parametrize("length", [MIN_PASSWORD_BYTES, MAX_PASSWORD_BYTES])
    def test_passwords_at_the_bounds_are_accepted(self, length: int) -> None:
        assert RegisterRequest(email="user@example.com", password="a" * length, username="marat")

    @pytest.mark.parametrize("length", [MIN_PASSWORD_BYTES - 1, MAX_PASSWORD_BYTES + 1, 0, 100_000])
    def test_passwords_outside_the_bounds_are_rejected(self, length: int) -> None:
        """The upper bound also stops a megabyte of text becoming bcrypt CPU cost."""
        with pytest.raises(ValidationError):
            RegisterRequest(email="user@example.com", password="a" * length, username="marat")

    @pytest.mark.parametrize(
        "email", ["", "no-at-sign", "user@", "@example.com", "a b@example.com"]
    )
    def test_a_malformed_email_is_rejected(self, email: str) -> None:
        with pytest.raises(ValidationError):
            RegisterRequest(email=email, password="correct-horse", username="marat")

    def test_an_email_longer_than_the_column_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RegisterRequest(
                email=f"{'a' * 70}@example.com", password="correct-horse", username="marat"
            )

    def test_a_username_is_optional(self) -> None:
        with pytest.raises(ValidationError):
            RegisterRequest(**VALID)

    @pytest.mark.parametrize("username", ["ab", "a" * 51, "has space", "has.dot", "has@sign", ""])
    def test_a_malformed_username_is_rejected(self, username: str) -> None:
        with pytest.raises(ValidationError):
            RegisterRequest(**VALID, username=username)

    def test_mixed_case_usernames_pass_the_edge_and_are_folded_later(self) -> None:
        """The pattern allows capitals so "MaRaT" is a valid request; the value object
        casefolds it. Rejecting it here would be a confusing 422 for a usable name."""
        assert RegisterRequest(**VALID, username="MaRaT").username == "MaRaT"


class TestLoginRequest:
    @pytest.mark.parametrize("email", ["", "not-an-email", "user@"])
    def test_a_malformed_email_is_accepted_so_the_use_case_can_answer_401(self, email: str) -> None:
        """A 422 here would tell an attacker which addresses are worth trying."""
        assert LoginRequest(email=email, password="correct-horse")

    @pytest.mark.parametrize("password", ["", "short", "a" * 73])
    def test_an_out_of_bounds_password_is_accepted_for_the_same_reason(self, password: str) -> None:
        assert LoginRequest(email="user@example.com", password=password)

    def test_an_absurdly_long_password_is_still_refused(self) -> None:
        with pytest.raises(ValidationError):
            LoginRequest(email="user@example.com", password="a" * 2000)


class TestAuthSchemas:
    def test_the_token_type_is_fixed(self) -> None:
        assert AccessTokenResponse(access_token="t", expires_in=900).token_type == "bearer"

    def test_a_different_token_type_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AccessTokenResponse(access_token="t", expires_in=900, token_type="basic")

    def test_the_refresh_body_is_optional(self) -> None:
        assert RefreshRequest().refresh_token is None

    def test_an_oversized_refresh_token_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            RefreshRequest(refresh_token="a" * 5000)
