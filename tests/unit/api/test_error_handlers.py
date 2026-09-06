"""The catch-all, which no end-to-end test can provoke without a deliberately broken route."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.app.core.errors.base import AppError, ConflictingFieldsError
from src.app.domain.users.errors.user_errors import (
    EmailAlreadyTakenError,
    UsernameAlreadyTakenError,
)
from src.app.presentation.api.errors.handlers import register_error_handlers


@pytest.fixture
def broken_client() -> TestClient:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("connection string postgres://user:hunter2@db/prod")

    return TestClient(app, raise_server_exceptions=False)


class TestUnexpectedErrors:
    def test_it_answers_500_in_the_envelope(self, broken_client: TestClient) -> None:
        response = broken_client.get("/boom")

        assert response.status_code == 500
        assert response.json() == {
            "error": {"code": "internal_error", "message": "Something went wrong."}
        }

    def test_the_internal_message_does_not_reach_the_client(
        self, broken_client: TestClient
    ) -> None:
        """The previous handler passed str(exc) through as a user-facing message, which
        is how a connection string ends up in a browser."""
        body = broken_client.get("/boom").text

        assert "hunter2" not in body
        assert "postgres" not in body
        assert "RuntimeError" not in body


class TestFieldsOnErrors:
    def test_an_error_that_blames_a_field_reports_it(self) -> None:
        assert [f.field for f in EmailAlreadyTakenError().fields] == ["email"]

    def test_an_error_that_blames_nothing_reports_nothing(self) -> None:
        assert AppError("something").fields == []

    def test_a_combined_conflict_reports_each_one(self) -> None:
        combined = ConflictingFieldsError([EmailAlreadyTakenError(), UsernameAlreadyTakenError()])

        assert [(f.field, f.code) for f in combined.fields] == [
            ("email", "email_already_taken"),
            ("username", "username_already_taken"),
        ]
