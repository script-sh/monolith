"""One shape for every failure, whatever produced it.

The API used to answer with three: the app's own {"error": ...}, FastAPI's
{"detail": [...]} for schema failures, and Starlette's {"detail": "..."} for routing.
A client had to carry a parser per shape and guess which it would get.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.e2e.conftest import registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

AUTH = "/api/v1/auth"


def envelope(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    assert {"code", "message"} <= set(body["error"]), body
    return dict(body["error"])


class TestEveryFailureUsesTheEnvelope:
    async def test_a_domain_error(self, client: httpx.AsyncClient) -> None:
        response = await client.post(
            f"{AUTH}/login", json={"email": "nobody@example.com", "password": "correct-horse"}
        )

        assert response.status_code == 401
        assert envelope(response)["code"] == "invalid_credentials"

    async def test_a_schema_failure(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/register", json=registration(email="nope"))

        assert response.status_code == 422
        assert envelope(response)["code"] == "validation_error"

    async def test_an_unknown_route(self, client: httpx.AsyncClient) -> None:
        response = await client.get("/api/v1/auth/nothing-here")

        assert response.status_code == 404
        assert envelope(response)["code"] == "not_found"

    async def test_a_wrong_method(self, client: httpx.AsyncClient) -> None:
        response = await client.get(f"{AUTH}/login")

        assert response.status_code == 405
        assert envelope(response)["code"] == "method_not_allowed"

    async def test_a_missing_body(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/login")

        assert response.status_code == 422
        assert envelope(response)["code"] == "validation_error"

    async def test_no_response_uses_the_old_detail_shape(self, client: httpx.AsyncClient) -> None:
        """The regression guard: any endpoint slipping back to FastAPI's default shape."""
        for response in [
            await client.post(f"{AUTH}/register", json=registration(email="nope")),
            await client.get("/api/v1/auth/nothing-here"),
            await client.get(f"{AUTH}/login"),
        ]:
            assert "detail" not in response.json()


class TestFieldPointers:
    async def test_a_schema_failure_names_the_field(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/register", json=registration(email="nope"))

        fields = envelope(response)["fields"]
        assert [f["field"] for f in fields] == ["email"]
        assert fields[0]["message"]

    async def test_several_bad_fields_are_all_named(self, client: httpx.AsyncClient) -> None:
        response = await client.post(
            f"{AUTH}/register", json=registration(email="nope", password="short")
        )

        assert {f["field"] for f in envelope(response)["fields"]} == {"email", "password"}

    async def test_the_location_prefix_is_stripped(self, client: httpx.AsyncClient) -> None:
        """'body' is where the value came from, not a field the user can correct."""
        response = await client.post(f"{AUTH}/register", json=registration(email="nope"))

        assert all(not f["field"].startswith("body") for f in envelope(response)["fields"])

    async def test_a_domain_error_names_its_field(self, client: httpx.AsyncClient) -> None:
        """B-07: no code-to-field table on the client."""
        await client.post(f"{AUTH}/register", json=registration())

        response = await client.post(f"{AUTH}/register", json=registration(username="someoneelse"))

        assert envelope(response)["fields"] == [
            {
                "field": "email",
                "code": "email_already_taken",
                "message": "This email is already registered.",
            }
        ]

    async def test_an_error_with_no_field_omits_the_key(self, client: httpx.AsyncClient) -> None:
        """A wrong password blames no single input; an empty list would invite the client
        to render a highlight against nothing."""
        response = await client.post(
            f"{AUTH}/login", json={"email": "nobody@example.com", "password": "correct-horse"}
        )

        assert "fields" not in envelope(response)


async def test_the_unauthenticated_header_survives(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/users/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert envelope(response)["code"] == "invalid_credentials"
