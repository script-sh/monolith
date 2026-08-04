"""Cases Postgres cannot be made to produce through the mapper, so they are exercised directly."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    UsernameAlreadyTakenError,
)
from src.app.infrastructure.persistence.sqlalchemy.repositories.user_repository import (
    translate_integrity_error,
)


class Diagnostics:
    def __init__(self, constraint_name: str | None) -> None:
        self.constraint_name = constraint_name


class DriverError(Exception):
    def __init__(self, constraint_name: str | None) -> None:
        super().__init__("driver failure")
        self.diag = Diagnostics(constraint_name)


def integrity_error(orig: Exception) -> IntegrityError:
    return IntegrityError("INSERT INTO users ...", None, orig)


def test_a_duplicate_email_constraint_becomes_a_conflict() -> None:
    translated = translate_integrity_error(integrity_error(DriverError("uq_users_email")))

    assert isinstance(translated, EmailAlreadyTakenError)


def test_a_duplicate_username_constraint_becomes_a_different_conflict() -> None:
    translated = translate_integrity_error(integrity_error(DriverError("uq_users_username")))

    assert isinstance(translated, UsernameAlreadyTakenError)


@pytest.mark.parametrize(
    "constraint",
    [
        "pk_users",
        "fk_refresh_tokens_user_id_users",
        "some_future_constraint",
        None,
        "",
    ],
)
def test_any_other_constraint_surfaces_unchanged(constraint: str | None) -> None:
    """Disguising an unknown violation as a 409 would hide a real bug behind a plausible error."""
    original = integrity_error(DriverError(constraint))

    assert translate_integrity_error(original) is original


@pytest.mark.parametrize("constraint", ["uq_users_email_old", "xuq_users_email", "UQ_USERS_EMAIL"])
def test_matching_is_exact_not_partial(constraint: str) -> None:
    original = integrity_error(DriverError(constraint))

    assert translate_integrity_error(original) is original


def test_a_driver_error_without_diagnostics_surfaces_unchanged() -> None:
    """Not every DBAPI exposes diag, so the lookup must not assume it exists."""
    original = integrity_error(Exception("no diagnostics here"))

    assert translate_integrity_error(original) is original
