"""Usernames as public identity, over HTTP against a real database."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import AUTH, EMAIL, ME, PASSWORD, USERNAME, registration

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

PROFILES = "/api/v1/users"


async def register(client: httpx.AsyncClient, **overrides: object) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration(**overrides))


class TestPublicProfile:
    async def test_it_serves_a_handle_and_a_join_date(self, client: httpx.AsyncClient) -> None:
        await register(client)

        profile = await client.get(f"{PROFILES}/{USERNAME}")

        assert profile.status_code == 200
        assert profile.json()["username"] == USERNAME
        assert profile.json()["joined_at"]

    async def test_it_never_exposes_the_email(self, client: httpx.AsyncClient) -> None:
        """A visitor gets a handle and a date; the address is the account's business."""
        await register(client)

        body = (await client.get(f"{PROFILES}/{USERNAME}")).json()

        assert set(body) == {"username", "joined_at"}
        assert EMAIL not in str(body)

    async def test_it_needs_no_authentication(self, bare_client: httpx.AsyncClient) -> None:
        async with bare_client as bare:
            await bare.post(f"{AUTH}/register", json=registration())

            assert (await bare.get(f"{PROFILES}/{USERNAME}")).status_code == 200

    async def test_an_unknown_handle_is_missing(self, client: httpx.AsyncClient) -> None:
        assert (await client.get(f"{PROFILES}/nobody")).status_code == 404

    @pytest.mark.parametrize("malformed", ["a--b", "-x", "12345", "has%20space", "ab"])
    async def test_a_malformed_handle_is_missing_not_invalid(
        self, client: httpx.AsyncClient, malformed: str
    ) -> None:
        """422 would enumerate which strings are even well-formed."""
        assert (await client.get(f"{PROFILES}/{malformed}")).status_code == 404

    async def test_me_still_resolves_to_the_authenticated_user(
        self, client: httpx.AsyncClient
    ) -> None:
        """`me` is reserved, so the literal route can never be shadowed by a handle."""
        created = await register(client)
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        assert (await client.get(ME, headers=headers)).json()["email"] == EMAIL


class TestUniqueness:
    async def test_a_taken_handle_is_refused(self, client: httpx.AsyncClient) -> None:
        await register(client)

        second = await register(client, email="other@example.com")

        assert second.status_code == 409
        assert second.json()["error"]["code"] == "username_already_taken"

    async def test_a_handle_differing_only_by_case_is_refused(
        self, client: httpx.AsyncClient
    ) -> None:
        await register(client)

        second = await register(client, email="other@example.com", username=USERNAME.upper())

        assert second.status_code == 409

    async def test_a_look_alike_handle_is_refused(self, client: httpx.AsyncClient) -> None:
        """paypa1 must not be registrable beside paypal."""
        await register(client, username="paypal")

        second = await register(client, email="other@example.com", username="paypa1")

        assert second.status_code == 409

    @pytest.mark.parametrize("reserved", ["admin", "api", "pull", "docs", "ghost"])
    async def test_a_reserved_handle_is_refused_as_a_conflict(
        self, client: httpx.AsyncClient, reserved: str
    ) -> None:
        """409, not 422: a reserved handle is unavailable, not malformed, and a form that
        branches on the field rather than the status sees no difference.

        `me` and `u` are reserved as route names but too short to be handles, so the shape
        rule refuses them first and they answer 422 - which is why they are not listed here.
        """
        response = await register(client, username=reserved)

        assert response.status_code == 409
        body = response.json()["error"]
        assert body["code"] == "username_reserved"
        assert [field["field"] for field in body["fields"]] == ["username"]

    async def test_registration_requires_a_handle(self, client: httpx.AsyncClient) -> None:
        response = await client.post(
            f"{AUTH}/register", json={"email": EMAIL, "password": PASSWORD}
        )

        assert response.status_code == 422

    async def test_a_registered_handle_counts_as_claimed(self, client: httpx.AsyncClient) -> None:
        """Chosen at signup means chosen for good - there is no rename."""
        created = await register(client)
        headers = {"Authorization": f"Bearer {created.json()['access_token']}"}

        assert (await client.get(ME, headers=headers)).json()["username"] == USERNAME
