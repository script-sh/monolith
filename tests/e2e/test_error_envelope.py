"""One shape for every failure, whatever produced it.

The API used to answer with three: the app's own {"error": ...}, FastAPI's
{"detail": [...]} for schema failures, and Starlette's {"detail": "..."} for routing.
A client had to carry a parser per shape and guess which it would get.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from tests.e2e.conftest import registration
from tests.e2e.test_playbooks import PLAYBOOKS, create, package, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

AUTH = "/api/v1/auth"
BAD_CREDENTIALS = {"email": "nobody@example.com", "password": "correct-horse"}


def envelope(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    # "detail" is the shape a route slipping back to a FastAPI default would emit.
    assert set(body) == {"error"}, body
    assert {"code", "message"} <= set(body["error"]), body
    return dict(body["error"])


async def test_the_shapes_that_used_to_differ_now_agree(client: httpx.AsyncClient) -> None:
    """FastAPI emitted {"detail": [...]} for a schema failure and Starlette
    {"detail": "..."} for routing, while the app used its own envelope."""
    schema = await client.post(f"{AUTH}/register", json=registration(email="nope"))
    routing = await client.get(f"{AUTH}/nothing-here")
    domain = await client.post(f"{AUTH}/login", json=BAD_CREDENTIALS)

    assert envelope(schema)["code"] == "validation_error"
    assert envelope(routing)["code"] == "not_found"
    assert envelope(domain)["code"] == "invalid_credentials"


async def test_several_bad_fields_are_named_at_once(client: httpx.AsyncClient) -> None:
    """'body' is stripped from the pointer: it is where the value came from, not a field
    the user can correct."""
    response = await client.post(
        f"{AUTH}/register", json=registration(email="nope", password="short")
    )

    fields = envelope(response)["fields"]
    assert {f["field"] for f in fields} == {"email", "password"}
    assert all(f["message"] for f in fields)


async def test_a_domain_error_names_its_field_too(client: httpx.AsyncClient) -> None:
    """B-07: the same shape as a schema failure, so the client keeps no code-to-field table."""
    await client.post(f"{AUTH}/register", json=registration())

    response = await client.post(f"{AUTH}/register", json=registration(username="someoneelse"))

    assert envelope(response)["fields"] == [
        {
            "field": "email",
            "code": "email_already_taken",
            "message": "This email is already registered.",
        }
    ]


async def test_an_error_that_blames_nothing_omits_the_key(client: httpx.AsyncClient) -> None:
    """An empty list would invite the client to render a highlight against no field."""
    response = await client.post(f"{AUTH}/login", json=BAD_CREDENTIALS)

    assert "fields" not in envelope(response)
    assert response.headers["www-authenticate"] == "Bearer"


class TestThePlaybookCodesUseTheSameShape:
    """Every new code in this slice, in the one envelope, so the client keeps no second
    parser and no code-to-field table of its own."""

    async def test_a_missing_playbook_blames_nothing(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        response = await client.get(f"{PLAYBOOKS}/{uuid4()}", headers=headers)

        assert response.status_code == 404
        assert envelope(response)["code"] == "playbook_not_found"
        assert "fields" not in envelope(response)

    async def test_a_missing_version_blames_nothing(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        response = await client.get(f"/api/v1/versions/{uuid4()}", headers=headers)

        assert response.status_code == 404
        assert envelope(response)["code"] == "version_not_found"

    async def test_an_unchanged_version_is_a_conflict(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        created = await create(client, headers)

        response = await client.post(
            f"{PLAYBOOKS}/{created.json()['id']}/versions",
            headers=headers,
            json={"steps": [package("nginx")]},
        )

        assert response.status_code == 409
        assert envelope(response)["code"] == "version_unchanged"

    async def test_a_bad_target_names_its_field(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)

        response = await create(client, headers, os_target="plan9")

        assert envelope(response)["fields"] == [
            {
                "field": "os_target",
                "code": "invalid_os_target",
                "message": "Supported targets are: ubuntu, debian, alpine.",
            }
        ]

    async def test_a_mistyped_confirmation_names_its_field(self, client: httpx.AsyncClient) -> None:
        headers = await sign_in(client)
        created = await create(client, headers)

        response = await client.post(
            f"{PLAYBOOKS}/{created.json()['id']}/delete",
            headers=headers,
            json={"confirm_title": "not the title"},
        )

        assert response.status_code == 422
        assert [field["field"] for field in envelope(response)["fields"]] == ["confirm_title"]

    async def test_somebody_else_s_playbook_blames_nothing(self, client: httpx.AsyncClient) -> None:
        owner = await sign_in(client)
        created = await create(client, owner)
        stranger = await sign_in(client, email="other@example.com", username="stranger")

        response = await client.get(f"{PLAYBOOKS}/{created.json()['id']}", headers=stranger)

        assert response.status_code == 403
        assert envelope(response)["code"] == "forbidden"
        assert "fields" not in envelope(response)
