"""The whole password session lifecycle over HTTP, against a real database."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.domain.users.value_objects.password import MAX_PASSWORD_BYTES, MIN_PASSWORD_BYTES

if TYPE_CHECKING:
    import httpx

from tests.e2e.conftest import registration

pytestmark = pytest.mark.integration

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
AUTH = "/api/v1/auth"
ME = "/api/v1/users/me"


async def register(client: httpx.AsyncClient, **overrides: Any) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration(**overrides))


def bearer(response: httpx.Response) -> dict[str, str]:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


class TestRegistration:
    async def test_it_returns_a_token_and_sets_the_cookie(self, client: httpx.AsyncClient) -> None:
        response = await register(client)

        assert response.status_code == 201
        assert response.json()["token_type"] == "bearer"
        assert response.json()["expires_in"] == 900
        assert "refresh_token" in response.cookies

    async def test_the_cookie_is_locked_down(self, client: httpx.AsyncClient) -> None:
        """HttpOnly keeps it from JavaScript and SameSite=Strict is what makes a separate
        CSRF token unnecessary on the refresh endpoint."""
        header = (await register(client)).headers["set-cookie"]

        assert "HttpOnly" in header
        assert "Secure" in header
        assert "SameSite=strict" in header
        assert "Path=/api/v1/auth" in header

    async def test_the_response_never_carries_the_refresh_token(
        self, client: httpx.AsyncClient
    ) -> None:
        assert "refresh_token" not in (await register(client)).json()

    async def test_a_duplicate_email_conflicts(self, client: httpx.AsyncClient) -> None:
        await register(client)

        response = await register(client)

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "email_already_taken"

    async def test_a_duplicate_username_is_told_apart(self, client: httpx.AsyncClient) -> None:
        await register(client, username="marat")

        response = await register(client, email="other@example.com", username="marat")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "username_already_taken"

    @pytest.mark.parametrize("length", [MIN_PASSWORD_BYTES, MAX_PASSWORD_BYTES])
    async def test_passwords_at_the_bounds_are_accepted(
        self, client: httpx.AsyncClient, length: int
    ) -> None:
        response = await register(client, password="a" * length)

        assert response.status_code == 201

    @pytest.mark.parametrize("length", [MIN_PASSWORD_BYTES - 1, MAX_PASSWORD_BYTES + 1])
    async def test_passwords_outside_the_bounds_are_refused(
        self, client: httpx.AsyncClient, length: int
    ) -> None:
        response = await register(client, password="a" * length)

        assert response.status_code == 422


class TestAuthenticatedAccess:
    async def test_the_new_token_identifies_the_user(self, client: httpx.AsyncClient) -> None:
        created = await register(client, username="marat")

        response = await client.get(ME, headers=bearer(created))

        assert response.status_code == 200
        assert response.json()["email"] == EMAIL
        assert response.json()["username"] == "marat"
        assert response.json()["email_verified_at"] is None

    async def test_the_profile_leaks_no_password_material(self, client: httpx.AsyncClient) -> None:
        created = await register(client)

        body = (await client.get(ME, headers=bearer(created))).text

        assert "password" not in body.lower()

    @pytest.mark.parametrize(
        "header",
        [None, "Bearer", "Bearer garbage", "Basic dXNlcjpwYXNz", "garbage"],
    )
    async def test_a_bad_authorization_header_is_401(
        self, client: httpx.AsyncClient, header: str | None
    ) -> None:
        response = await client.get(ME, headers={"Authorization": header} if header else {})

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    async def test_a_refresh_token_is_not_accepted_as_an_access_token(
        self, client: httpx.AsyncClient
    ) -> None:
        """Otherwise a thirty-day token would grant API access for its whole life."""
        await register(client)
        refresh_token = client.cookies["refresh_token"]

        response = await client.get(ME, headers={"Authorization": f"Bearer {refresh_token}"})

        assert response.status_code == 401


class TestLogin:
    async def test_correct_credentials_return_a_new_session(
        self, client: httpx.AsyncClient
    ) -> None:
        created = await register(client)

        response = await client.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

        assert response.status_code == 200
        assert response.json()["access_token"] != created.json()["access_token"]

    async def test_login_is_case_insensitive(self, client: httpx.AsyncClient) -> None:
        await register(client)

        response = await client.post(
            f"{AUTH}/login", json={"email": EMAIL.upper(), "password": PASSWORD}
        )

        assert response.status_code == 200

    async def test_every_failure_looks_identical(self, client: httpx.AsyncClient) -> None:
        """A wrong password, an unknown address and a malformed one must be
        indistinguishable, or the endpoint becomes an account-enumeration oracle."""
        await register(client)
        attempts = [
            {"email": EMAIL, "password": "wrong-horse"},
            {"email": "nobody@example.com", "password": PASSWORD},
            {"email": "not-an-email", "password": PASSWORD},
            {"email": "", "password": ""},
        ]

        responses = [await client.post(f"{AUTH}/login", json=payload) for payload in attempts]

        assert {r.status_code for r in responses} == {401}
        assert len({r.text for r in responses}) == 1


class TestRotation:
    async def test_the_cookie_alone_is_enough_to_refresh(self, client: httpx.AsyncClient) -> None:
        created = await register(client)
        first_cookie = client.cookies["refresh_token"]

        response = await client.post(f"{AUTH}/refresh")

        assert response.status_code == 200
        assert response.json()["access_token"] != created.json()["access_token"]
        assert client.cookies["refresh_token"] != first_cookie

    async def test_the_body_works_when_no_cookie_is_present(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """The path a curl or CLI client depends on."""
        await register(client)
        token = client.cookies["refresh_token"]

        async with bare_client as bare:
            response = await bare.post(f"{AUTH}/refresh", json={"refresh_token": token})

        assert response.status_code == 200

    async def test_rotation_survives_repetition(self, client: httpx.AsyncClient) -> None:
        await register(client)

        for _ in range(3):
            assert (await client.post(f"{AUTH}/refresh")).status_code == 200

    @pytest.mark.parametrize("body", [None, {"refresh_token": "garbage"}, {}])
    async def test_a_missing_or_bad_token_is_401(
        self, bare_client: httpx.AsyncClient, body: dict[str, str] | None
    ) -> None:
        async with bare_client as bare:
            response = await bare.post(f"{AUTH}/refresh", json=body)

        assert response.status_code == 401

    async def test_an_access_token_cannot_be_refreshed(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        created = await register(client)

        async with bare_client as bare:
            response = await bare.post(
                f"{AUTH}/refresh", json={"refresh_token": created.json()["access_token"]}
            )

        assert response.status_code == 401


class TestReplay:
    async def test_reusing_a_rotated_token_is_refused(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        await register(client)
        stolen = client.cookies["refresh_token"]
        await client.post(f"{AUTH}/refresh")

        async with bare_client as bare:
            response = await bare.post(f"{AUTH}/refresh", json={"refresh_token": stolen})

        assert response.status_code == 401

    async def test_a_replay_kills_the_live_session_too(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """The whole point of the policy: a thief holding one copy means the chain is
        compromised, so the legitimate user is signed out rather than left exposed."""
        await register(client)
        stolen = client.cookies["refresh_token"]
        await client.post(f"{AUTH}/refresh")

        async with bare_client as bare:
            await bare.post(f"{AUTH}/refresh", json={"refresh_token": stolen})

        assert (await client.post(f"{AUTH}/refresh")).status_code == 401

    async def test_a_replay_is_indistinguishable_from_a_forgery(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        await register(client)
        stolen = client.cookies["refresh_token"]
        await client.post(f"{AUTH}/refresh")

        async with bare_client as bare:
            replay = await bare.post(f"{AUTH}/refresh", json={"refresh_token": stolen})
            forged = await bare.post(f"{AUTH}/refresh", json={"refresh_token": "garbage"})

        assert replay.status_code == forged.status_code
        assert replay.text == forged.text

    async def test_another_account_is_unaffected(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        await register(client)
        stolen = client.cookies["refresh_token"]
        await client.post(f"{AUTH}/refresh")
        async with bare_client as bare:
            bystander = await bare.post(
                f"{AUTH}/register",
                json=registration(email="other@example.com", username="bystander"),
            )
            await bare.post(f"{AUTH}/refresh", json={"refresh_token": stolen})

            assert (await bare.get(ME, headers=bearer(bystander))).status_code == 200


class TestLogout:
    async def test_it_ends_the_session_and_clears_the_cookie(
        self, client: httpx.AsyncClient
    ) -> None:
        await register(client)

        response = await client.post(f"{AUTH}/logout")

        assert response.status_code == 204
        assert (await client.post(f"{AUTH}/refresh")).status_code == 401

    async def test_logging_out_twice_is_not_an_error(self, client: httpx.AsyncClient) -> None:
        await register(client)
        await client.post(f"{AUTH}/logout")

        assert (await client.post(f"{AUTH}/logout")).status_code == 204

    async def test_logging_out_without_a_session_is_not_an_error(
        self, bare_client: httpx.AsyncClient
    ) -> None:
        async with bare_client as bare:
            assert (await bare.post(f"{AUTH}/logout")).status_code == 204

    async def test_a_logout_that_presents_no_access_token_cannot_revoke_one(
        self, client: httpx.AsyncClient
    ) -> None:
        """Revocation is per token, so a logout sent without the bearer header ends only the
        refresh chain. A client that sends the header - as the UI does - kills it outright,
        which test_access_revocation covers."""
        created = await register(client)
        await client.post(f"{AUTH}/logout")

        assert (await client.get(ME, headers=bearer(created))).status_code == 200


class TestLogoutEverywhere:
    async def test_it_ends_sessions_on_every_device(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        created = await register(client)
        async with bare_client as other_device:
            await other_device.post(f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD})

            response = await client.post(f"{AUTH}/logout-all", headers=bearer(created))

            assert response.status_code == 204
            assert (await other_device.post(f"{AUTH}/refresh")).status_code == 401
        assert (await client.post(f"{AUTH}/refresh")).status_code == 401

    async def test_it_requires_authentication(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/logout-all")

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"


async def test_health_is_not_versioned(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health")).status_code == 200
    assert (await client.get("/api/v1/health")).status_code == 404
