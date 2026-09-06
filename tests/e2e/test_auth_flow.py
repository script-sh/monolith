"""The whole password session lifecycle over HTTP, against a real database."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from src.app.domain.users.value_objects.password import MAX_PASSWORD_BYTES, MIN_PASSWORD_BYTES

if TYPE_CHECKING:
    from collections.abc import Callable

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

        response = await register(client, username="someoneelse")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "email_already_taken"
        assert [f["field"] for f in response.json()["error"]["fields"]] == ["email"]

    async def test_a_duplicate_username_is_told_apart(self, client: httpx.AsyncClient) -> None:
        await register(client, username="marat")

        response = await register(client, email="other@example.com", username="marat")

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "username_already_taken"
        assert [f["field"] for f in response.json()["error"]["fields"]] == ["username"]

    async def test_both_clashing_are_reported_together(self, client: httpx.AsyncClient) -> None:
        """B-07: otherwise the user fixes the email, resubmits, and only then hears
        about the username - two round trips for one form."""
        await register(client)

        response = await register(client)

        assert response.status_code == 409
        reported = {f["field"]: f["code"] for f in response.json()["error"]["fields"]}
        assert reported == {
            "email": "email_already_taken",
            "username": "username_already_taken",
        }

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
        self,
        client: httpx.AsyncClient,
        bare_client: httpx.AsyncClient,
        age_revocations: Callable[[int], None],
    ) -> None:
        """The whole point of the policy: a thief holding one copy means the chain is
        compromised, so the legitimate user is signed out rather than left exposed.

        Aged past the grace window, without which this is a tab race, not a theft."""
        await register(client)
        stolen = client.cookies["refresh_token"]
        await client.post(f"{AUTH}/refresh")
        age_revocations(3600)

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


class TestConcurrentRefresh:
    async def test_two_tabs_racing_through_one_cookie_keep_the_session(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """B-01. The third call is the actual guard: without it the test still passes
        when every session was revoked, because two 401s look the same as one."""
        await register(client)
        shared = client.cookies["refresh_token"]

        async with bare_client as tabs:
            first, second = await asyncio.gather(
                tabs.post(f"{AUTH}/refresh", json={"refresh_token": shared}),
                tabs.post(f"{AUTH}/refresh", json={"refresh_token": shared}),
                return_exceptions=False,
            )

            assert sorted([first.status_code, second.status_code]) == [200, 401]

            winner = first if first.status_code == 200 else second
            # Cleared so the body token is used rather than the cookie just set.
            tabs.cookies.clear()
            again = await tabs.post(
                f"{AUTH}/refresh",
                json={"refresh_token": winner.cookies["refresh_token"]},
            )

        assert again.status_code == 200

    async def test_logging_out_then_retrying_spares_other_devices(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """B-15. A CLI holds its refresh token, logs out, then retries with the stale
        copy; that must not sign the user's other machines out."""
        await register(client)
        cli_token = client.cookies["refresh_token"]

        async def by_body(cli: httpx.AsyncClient, path: str, token: str) -> httpx.Response:
            # Cleared every time, because the cookie would otherwise win over the body
            # and the call would act on whichever session was last issued.
            cli.cookies.clear()
            return await cli.post(f"{AUTH}/{path}", json={"refresh_token": token})

        async with bare_client as cli:
            other_device = await cli.post(
                f"{AUTH}/login", json={"email": EMAIL, "password": PASSWORD}
            )
            other_token = other_device.cookies["refresh_token"]

            await by_body(cli, "logout", cli_token)
            stale = await by_body(cli, "refresh", cli_token)
            survivor = await by_body(cli, "refresh", other_token)

        assert stale.status_code == 401
        assert survivor.status_code == 200


class TestSessionProbe:
    async def test_it_reports_a_live_session_without_rotating_it(
        self, client: httpx.AsyncClient
    ) -> None:
        """The reason it exists: the cookie must be the same afterwards, or every cold
        load would burn a rotation and could race a second tab."""
        await register(client)
        before = client.cookies["refresh_token"]

        response = await client.get(f"{AUTH}/session")

        assert response.status_code == 200
        assert response.json()["authenticated"] is True
        assert response.json()["user"]["email"] == EMAIL
        assert client.cookies["refresh_token"] == before
        assert "set-cookie" not in response.headers

    async def test_no_cookie_is_answered_with_200_not_401(
        self, bare_client: httpx.AsyncClient
    ) -> None:
        """A 401 would make the commonest cold-load case an error path for the client."""
        async with bare_client as anonymous:
            response = await anonymous.get(f"{AUTH}/session")

        assert response.status_code == 200
        assert response.json() == {"authenticated": False, "user": None}

    async def test_it_stays_readable_after_logout(self, client: httpx.AsyncClient) -> None:
        await register(client)
        await client.post(f"{AUTH}/logout")

        response = await client.get(f"{AUTH}/session")

        assert response.status_code == 200
        assert response.json()["authenticated"] is False

    async def test_probing_repeatedly_keeps_the_session_usable(
        self, client: httpx.AsyncClient
    ) -> None:
        await register(client)

        for _ in range(3):
            assert (await client.get(f"{AUTH}/session")).json()["authenticated"] is True

        assert (await client.post(f"{AUTH}/refresh")).status_code == 200


class TestCheckEmail:
    async def test_it_reports_a_registered_address(self, client: httpx.AsyncClient) -> None:
        await register(client)

        response = await client.post(f"{AUTH}/check-email", json={"email": EMAIL})

        assert response.status_code == 200
        assert response.json() == {"exists": True}

    async def test_it_reports_an_unknown_address(self, client: httpx.AsyncClient) -> None:
        response = await client.post(f"{AUTH}/check-email", json={"email": "nobody@example.com"})

        assert response.status_code == 200
        assert response.json() == {"exists": False}

    async def test_it_agrees_with_what_registration_will_do(
        self, client: httpx.AsyncClient
    ) -> None:
        """The funnel breaks if the probe says free and the signup then answers 409."""
        await register(client)

        probe = await client.post(f"{AUTH}/check-email", json={"email": EMAIL.upper()})
        signup = await register(client, username="someoneelse")

        assert probe.json()["exists"] is True
        assert signup.status_code == 409

    async def test_a_malformed_address_uses_the_error_envelope(
        self, client: httpx.AsyncClient
    ) -> None:
        response = await client.post(f"{AUTH}/check-email", json={"email": "nope"})

        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_email"
        assert [f["field"] for f in response.json()["error"]["fields"]] == ["email"]

    async def test_it_leaks_no_more_than_the_boolean(self, client: httpx.AsyncClient) -> None:
        """No username, no timestamps: the funnel needs one bit and gets one bit."""
        await register(client)

        response = await client.post(f"{AUTH}/check-email", json={"email": EMAIL})

        assert set(response.json()) == {"exists"}


class TestSessionProbeOverBearer:
    async def test_a_client_with_no_cookie_can_still_ask(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """Q7: the CLI holds a token, not a cookie jar, and needs the same one endpoint."""
        created = await register(client)

        async with bare_client as cli:
            cli.cookies.clear()
            response = await cli.get(f"{AUTH}/session", headers=bearer(created))

        assert response.status_code == 200
        assert response.json()["authenticated"] is True
        assert response.json()["user"]["email"] == EMAIL

    async def test_a_signed_out_token_reports_no_session(
        self, client: httpx.AsyncClient, bare_client: httpx.AsyncClient
    ) -> None:
        """logout-all revokes the access token too, so the probe must agree with it."""
        created = await register(client)
        await client.post(f"{AUTH}/logout-all", headers=bearer(created))

        async with bare_client as cli:
            cli.cookies.clear()
            response = await cli.get(f"{AUTH}/session", headers=bearer(created))

        assert response.status_code == 200
        assert response.json()["authenticated"] is False

    async def test_a_garbage_bearer_is_still_a_200(self, bare_client: httpx.AsyncClient) -> None:
        async with bare_client as cli:
            response = await cli.get(f"{AUTH}/session", headers={"Authorization": "Bearer garbage"})

        assert response.status_code == 200
        assert response.json() == {"authenticated": False, "user": None}
