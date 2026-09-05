"""CORS is what lets the browser reach the API at all, so the failure modes matter more
than the happy path: a header missing from an error response turns that error into an
opaque network failure in the console, with no status to act on."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

pytestmark = pytest.mark.integration

ALLOWED = "http://localhost:3000"
DENIED = "https://evil.example"
LOGIN = "/api/v1/auth/login"


@pytest.fixture
async def cors_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Built on the shared app fixture so the tables and the throttle are flushed too;
    a private app would carry throttle state from earlier tests and answer 429."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as client,
    ):
        yield client


async def preflight(client: httpx.AsyncClient, origin: str) -> httpx.Response:
    return await client.options(
        LOGIN,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )


class TestPreflight:
    async def test_an_allowed_origin_is_answered(self, cors_client: httpx.AsyncClient) -> None:
        response = await preflight(cors_client, ALLOWED)

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ALLOWED

    async def test_credentials_are_permitted(self, cors_client: httpx.AsyncClient) -> None:
        """Without this the browser drops the refresh cookie on every response."""
        assert (await preflight(cors_client, ALLOWED)).headers[
            "access-control-allow-credentials"
        ] == "true"

    async def test_the_origin_is_echoed_rather_than_wildcarded(
        self, cors_client: httpx.AsyncClient
    ) -> None:
        assert (await preflight(cors_client, ALLOWED)).headers["access-control-allow-origin"] != "*"

    async def test_the_result_is_cacheable(self, cors_client: httpx.AsyncClient) -> None:
        assert (await preflight(cors_client, ALLOWED)).headers["access-control-max-age"] == "600"

    async def test_an_unknown_origin_gets_no_permission(
        self, cors_client: httpx.AsyncClient
    ) -> None:
        assert "access-control-allow-origin" not in (await preflight(cors_client, DENIED)).headers

    async def test_a_trailing_slash_does_not_match(self, cors_client: httpx.AsyncClient) -> None:
        """Why the settings validator refuses one: a browser sends a bare origin."""
        response = await preflight(cors_client, f"{ALLOWED}/")

        assert "access-control-allow-origin" not in response.headers


class TestRealRequests:
    async def test_a_success_carries_the_header(self, cors_client: httpx.AsyncClient) -> None:
        response = await cors_client.get("/health", headers={"Origin": ALLOWED})

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == ALLOWED

    async def test_a_401_still_carries_the_header(self, cors_client: httpx.AsyncClient) -> None:
        """Otherwise the browser hides the 401 and the frontend cannot tell a wrong
        password from a network outage."""
        response = await cors_client.post(
            LOGIN,
            json={"email": "nobody@example.com", "password": "correct-horse"},
            headers={"Origin": ALLOWED},
        )

        assert response.status_code == 401
        assert response.headers["access-control-allow-origin"] == ALLOWED
        assert response.headers["access-control-allow-credentials"] == "true"

    async def test_a_422_still_carries_the_header(self, cors_client: httpx.AsyncClient) -> None:
        response = await cors_client.post(
            "/api/v1/auth/register",
            json={"email": "not-an-email", "password": "short"},
            headers={"Origin": ALLOWED},
        )

        assert response.status_code == 422
        assert response.headers["access-control-allow-origin"] == ALLOWED

    async def test_a_rejected_host_still_carries_the_header(
        self, cors_client: httpx.AsyncClient
    ) -> None:
        """CORS sits outside host validation, so a 400 from TrustedHostMiddleware still
        reaches the browser as a 400 rather than as a CORS failure."""
        response = await cors_client.get(
            "/health", headers={"Origin": ALLOWED, "Host": "not-allowed.example"}
        )

        assert response.status_code == 400
        assert response.headers["access-control-allow-origin"] == ALLOWED

    async def test_the_set_cookie_survives_a_cross_origin_register(
        self, cors_client: httpx.AsyncClient
    ) -> None:
        """The point of allow_credentials: the refresh cookie must reach the browser."""
        response = await cors_client.post(
            "/api/v1/auth/register",
            json={
                "email": "cors@example.com",
                "password": "correct-horse",
                "username": "corsuser",
            },
            headers={"Origin": ALLOWED},
        )

        assert response.status_code == 201
        assert "refresh_token" in response.headers.get("set-cookie", "")

    async def test_a_disallowed_origin_gets_no_header(self, cors_client: httpx.AsyncClient) -> None:
        response = await cors_client.get("/health", headers={"Origin": DENIED})

        assert "access-control-allow-origin" not in response.headers
