from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from src.app.core.config.settings import PlatformSettings, Settings

if TYPE_CHECKING:
    from collections.abc import Iterator

VALID_SECRET = "x" * 32


def build_client(**platform: Any) -> Iterator[TestClient]:
    from src.app.bootstrap import create_app

    settings = Settings(
        _env_file=None,
        JWT_SECRET_KEY=VALID_SECRET,
        BCRYPT_ROUNDS=4,
        platform=PlatformSettings(_env_file=None, ALLOWED_HOSTS="testserver", **platform),
    )
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from build_client()


def test_security_headers_are_present_on_a_success(client: TestClient) -> None:
    response = client.get("/health")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cross-origin-opener-policy"] == "same-origin"


def test_security_headers_are_present_on_a_miss(client: TestClient) -> None:
    """A 404 body is the kind of response that echoes input, so it needs them most."""
    response = client.get("/definitely-not-a-route")

    assert response.status_code == 404
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_an_unlisted_host_is_rejected_but_still_carries_headers() -> None:
    """Headers sit outside host validation, so its 400 is covered too."""
    for client in build_client():
        response = client.get("/health", headers={"host": "evil.example"})

        assert response.status_code == 400
        assert response.headers["x-content-type-options"] == "nosniff"


def test_hsts_is_absent_over_plain_http(client: TestClient) -> None:
    assert "strict-transport-security" not in client.get("/health").headers


def test_hsts_is_absent_when_a_client_forges_the_proto_header(client: TestClient) -> None:
    """No proxy is configured, so X-Forwarded-Proto is attacker-controlled noise."""
    response = client.get("/health", headers={"x-forwarded-proto": "https"})

    assert "strict-transport-security" not in response.headers


def test_hsts_is_set_behind_a_trusted_proxy_terminating_tls() -> None:
    for client in build_client(TRUSTED_PROXY_HOPS=1):
        response = client.get("/health", headers={"x-forwarded-proto": "https"})

        assert "max-age=31536000" in response.headers["strict-transport-security"]


def test_hsts_can_be_switched_off() -> None:
    for client in build_client(TRUSTED_PROXY_HOPS=1, ENABLE_HSTS=False):
        response = client.get("/health", headers={"x-forwarded-proto": "https"})

        assert "strict-transport-security" not in response.headers


def test_a_request_id_is_generated_when_absent(client: TestClient) -> None:
    request_id = client.get("/health").headers["x-request-id"]

    assert len(request_id) == 32


def test_a_valid_inbound_request_id_is_echoed(client: TestClient) -> None:
    response = client.get("/health", headers={"x-request-id": "trace-abc.123_XYZ"})

    assert response.headers["x-request-id"] == "trace-abc.123_XYZ"


@pytest.mark.parametrize(
    "hostile",
    ["with space", "a" * 129, "", 'quote"break'],
)
def test_a_hostile_inbound_request_id_is_replaced_not_reflected(
    client: TestClient, hostile: str
) -> None:
    response = client.get("/health", headers={"x-request-id": hostile})

    assert response.headers["x-request-id"] != hostile
    assert len(response.headers["x-request-id"]) == 32


def test_the_docs_are_absent_by_default(client: TestClient) -> None:
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_the_docs_can_be_enabled_and_then_relax_the_policy() -> None:
    for client in build_client(ENABLE_API_DOCS=True):
        assert client.get("/openapi.json").status_code == 200
        docs = client.get("/docs")

        assert docs.status_code == 200
        assert "default-src 'self'" in docs.headers["content-security-policy"]


def test_a_body_exactly_at_the_limit_is_accepted() -> None:
    for client in build_client(MAX_REQUEST_BYTES=200):
        response = client.post("/api/v1/auth/login", content=b"x" * 200)

        assert response.status_code != 413


def test_a_body_one_byte_over_the_limit_is_rejected() -> None:
    for client in build_client(MAX_REQUEST_BYTES=200):
        response = client.post("/api/v1/auth/login", content=b"x" * 201)

        assert response.status_code == 413
        assert response.json()["error"]["code"] == "payload_too_large"


def test_a_streamed_body_over_the_limit_is_rejected_without_a_declared_length() -> None:
    """A chunked request declares no Content-Length, so only counting as it arrives works."""

    def chunks() -> Iterator[bytes]:
        for _ in range(5):
            yield b"y" * 100

    for client in build_client(MAX_REQUEST_BYTES=200):
        response = client.post("/api/v1/auth/login", content=chunks())

        assert response.status_code == 413


def test_a_lying_content_length_is_still_caught_by_the_counter() -> None:
    for client in build_client(MAX_REQUEST_BYTES=200):
        response = client.post(
            "/api/v1/auth/login",
            content=b"z" * 400,
            headers={"content-length": "10"},
        )

        assert response.status_code == 413


def test_an_auth_body_is_capped_at_16_kib_below_the_global_limit(client: TestClient) -> None:
    """AV-5: the sign-in routes take a few short fields; the 1 MiB global limit let anonymous
    callers make every one of them parse a megabyte."""
    capped = client.post("/api/v1/auth/login", content=b"x" * (16 * 1024 + 1))
    fits = client.post("/api/v1/auth/login", content=b"x" * (16 * 1024))
    elsewhere = client.post("/api/v1/playbooks/validate", content=b"x" * (16 * 1024 + 1))

    assert capped.status_code == 413
    assert fits.status_code != 413
    assert elsewhere.status_code != 413


def test_a_response_from_the_api_is_never_stored(client: TestClient) -> None:
    """W12: login, refresh, MFA setup and token creation answer secrets in the body."""
    refused = client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "x"})
    assert refused.headers["cache-control"] == "no-store"


def test_a_route_that_sets_its_own_cache_policy_keeps_it(client: TestClient) -> None:
    assert client.get("/api/v1/modules").headers["cache-control"] == "public, max-age=3600"


def test_the_default_does_not_reach_outside_the_api(client: TestClient) -> None:
    assert "cache-control" not in client.get("/health").headers
