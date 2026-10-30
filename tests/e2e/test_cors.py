"""CORS is what lets the browser reach the API at all, so what matters is the failure
modes: a header missing from an error response turns that error into an opaque network
failure in the console, with no status the client can act on."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from src.app.bootstrap import CORS_METHODS

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

pytestmark = pytest.mark.integration

ALLOWED = "http://localhost:3000"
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


async def test_a_preflight_grants_credentialed_access(cors_client: httpx.AsyncClient) -> None:
    """Echoed rather than wildcarded, because a browser discards a credentialed response
    carrying '*' and the refresh cookie would silently never arrive."""
    response = await preflight(cors_client, ALLOWED)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED
    assert response.headers["access-control-allow-credentials"] == "true"
    assert response.headers["access-control-max-age"] == "600"


@pytest.mark.parametrize("origin", ["https://evil.example", f"{ALLOWED}/"])
async def test_an_origin_that_does_not_match_exactly_is_refused(
    cors_client: httpx.AsyncClient, origin: str
) -> None:
    """The trailing-slash case is why the settings validator refuses one: a browser sends
    a bare origin, so the slash would never match and fail as an opaque CORS error."""
    assert "access-control-allow-origin" not in (await preflight(cors_client, origin)).headers


async def test_the_headers_survive_a_failure(cors_client: httpx.AsyncClient) -> None:
    """Both layers: an error from a handler, and the 400 from host validation, which
    short-circuits before routing. CORS is outermost so either still reaches the browser."""
    handler = await cors_client.post(
        LOGIN,
        json={"email": "nobody@example.com", "password": "correct-horse"},
        headers={"Origin": ALLOWED},
    )
    middleware = await cors_client.get(
        "/health", headers={"Origin": ALLOWED, "Host": "not-allowed.example"}
    )

    assert (handler.status_code, middleware.status_code) == (401, 400)
    assert handler.headers["access-control-allow-origin"] == ALLOWED
    assert middleware.headers["access-control-allow-origin"] == ALLOWED


async def test_the_set_cookie_survives_a_cross_origin_register(
    cors_client: httpx.AsyncClient,
) -> None:
    """The point of allow_credentials: the refresh cookie must reach the browser."""
    response = await cors_client.post(
        "/api/v1/auth/register",
        json={"email": "cors@example.com", "password": "correct-horse", "username": "corsuser"},
        headers={"Origin": ALLOWED},
    )

    assert response.status_code == 201
    assert "refresh_token" in response.headers.get("set-cookie", "")


def test_every_api_method_passes_the_preflight(app: FastAPI) -> None:
    """A PUT route shipped while the allowlist named only POST, PATCH and DELETE: it worked from
    every test client and failed in the browser alone. Read from the schema, which lists every
    route the browser may call."""
    used = {method.upper() for path in app.openapi()["paths"].values() for method in path}

    assert "PUT" in used
    assert used <= set(CORS_METHODS)
