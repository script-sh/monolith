"""What a failed task attempt leaves in `tasks.last_error`, which admins read and logs carry."""

from __future__ import annotations

from psycopg import errors
from sqlalchemy.exc import IntegrityError

from src.app.worker.runner import _describe


def test_a_database_error_keeps_its_class_and_sqlstate_and_drops_the_values() -> None:
    driver = errors.UniqueViolation(
        'duplicate key value violates unique constraint "uq_users_email"\n'
        "DETAIL:  Key (email)=(alice@example.com) already exists."
    )
    error = IntegrityError(
        "INSERT INTO users (email) VALUES (%(email)s)", {"email": "alice@example.com"}, driver
    )

    assert "alice" in str(error)
    assert _describe(error) == "IntegrityError: sqlstate 23505"
