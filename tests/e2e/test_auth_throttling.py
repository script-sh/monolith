"""Throttling over HTTP, against a real database and a real Redis."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import httpx

from tests.e2e.conftest import registration

pytestmark = pytest.mark.integration

EMAIL = "user@example.com"
PASSWORD = "correct-horse"
AUTH = "/api/v1/auth"
MAX_FAILURES = 5


async def register(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(f"{AUTH}/register", json=registration())


async def attempt_login(
    client: httpx.AsyncClient, *, email: str = EMAIL, password: str = "wrong-password"
) -> httpx.Response:
    return await client.post(f"{AUTH}/login", json={"email": email, "password": password})


async def exhaust_failures(client: httpx.AsyncClient, *, email: str = EMAIL) -> None:
    for _ in range(MAX_FAILURES):
        response = await attempt_login(client, email=email)
        assert response.status_code == 401


async def test_the_attempt_after_the_limit_is_throttled(client: httpx.AsyncClient) -> None:
    await register(client)
    await exhaust_failures(client)

    throttled = await attempt_login(client)

    assert throttled.status_code == 429
    assert throttled.json()["error"]["code"] == "too_many_requests"
    assert int(throttled.headers["retry-after"]) >= 1


async def test_a_correct_password_is_refused_while_blocked(client: httpx.AsyncClient) -> None:
    """The block has to outrank valid credentials, or it stops being a brute-force limit."""
    await register(client)
    await exhaust_failures(client)

    response = await attempt_login(client, password=PASSWORD)

    assert response.status_code == 429


async def test_an_unknown_address_is_throttled_identically(client: httpx.AsyncClient) -> None:
    """If only real accounts reached a 429, the status code would reveal which exist."""
    await register(client)
    await exhaust_failures(client, email="nobody@example.com")

    unknown = await attempt_login(client, email="nobody@example.com")

    assert unknown.status_code == 429
    assert unknown.json()["error"]["code"] == "too_many_requests"


async def test_a_successful_login_clears_the_count(client: httpx.AsyncClient) -> None:
    await register(client)
    for _ in range(MAX_FAILURES - 1):
        assert (await attempt_login(client)).status_code == 401

    assert (await attempt_login(client, password=PASSWORD)).status_code == 200

    for _ in range(MAX_FAILURES - 1):
        assert (await attempt_login(client)).status_code == 401


async def test_a_separate_address_keeps_its_own_budget(client: httpx.AsyncClient) -> None:
    await register(client)
    await exhaust_failures(client)

    other = await attempt_login(client, email="someone-else@example.com")

    assert other.status_code == 401


async def test_registering_is_capped_per_window(client: httpx.AsyncClient) -> None:
    """Unauthenticated and ~250 ms of bcrypt per call, so this is the CPU-DoS surface."""
    for index in range(5):
        response = await client.post(
            f"{AUTH}/register",
            json=registration(email=f"user{index}@example.com", username=f"handle{index}"),
        )
        assert response.status_code == 201

    refused = await client.post(
        f"{AUTH}/register", json=registration(email="user6@example.com", username="handle6")
    )

    assert refused.status_code == 429
