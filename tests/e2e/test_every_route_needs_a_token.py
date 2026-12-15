from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from src.app.bootstrap import create_app
from tests.conftest import settings_for

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

V1 = "/api/v1"
DUMMY_UUID = "11111111-2222-3333-4444-555555555555"

PUBLIC = frozenset(
    {
        "GET /health",
        "GET /health/ready",
        f"POST {V1}/auth/register",
        f"POST {V1}/auth/login",
        f"POST {V1}/auth/otp/request",
        f"POST {V1}/auth/otp/verify",
        f"POST {V1}/auth/mfa/verify",
        f"POST {V1}/auth/refresh",
        f"POST {V1}/auth/handoff/exchange",
        f"POST {V1}/auth/logout",
        f"POST {V1}/auth/verify-email/confirm",
        f"POST {V1}/auth/password/forgot",
        f"POST {V1}/auth/password/reset",
        f"POST {V1}/auth/reactivate/confirm",
        f"GET {V1}/auth/session",
        f"POST {V1}/auth/check-email",
        f"GET {V1}/auth/oauth/providers",
        f"POST {V1}/auth/oauth/{{provider}}/start",
        f"POST {V1}/auth/oauth/{{provider}}/callback",
        f"GET {V1}/users/{{username}}",
        f"GET {V1}/modules",
        f"GET {V1}/signing-key",
        f"GET {V1}/catalog",
        f"GET {V1}/catalog/{{playbook_id}}",
        f"POST {V1}/agent/enroll",
        f"POST {V1}/agent/heartbeat",
        f"POST {V1}/agent/live",
        f"GET {V1}/agent/jobs/next",
        f"POST {V1}/agent/jobs/{{job_id}}/progress",
        f"POST {V1}/agent/jobs/{{job_id}}/finish",
    }
)


def _schema() -> dict[str, Any]:
    return create_app(settings_for("postgresql+psycopg://u:p@localhost:5432/d")).openapi()


def _dummy(parameter: dict[str, Any]) -> str:
    schema = parameter["schema"]
    if "enum" in schema:
        return str(schema["enum"][0])
    if schema.get("type") == "integer":
        return "1"
    if schema.get("format") == "uuid":
        return DUMMY_UUID
    return "x"


def _operations() -> list[tuple[str, str, str]]:
    found = []
    for template, operations in _schema()["paths"].items():
        for method, operation in operations.items():
            url = template
            for parameter in operation.get("parameters", []):
                if parameter["in"] == "path":
                    url = url.replace(f"{{{parameter['name']}}}", _dummy(parameter))
            found.append((method.upper(), template, url))
    return found


OPERATIONS = _operations()


def test_every_public_route_still_exists() -> None:
    assert PUBLIC - {f"{method} {template}" for method, template, _ in OPERATIONS} == set()


@pytest.mark.parametrize(
    ("method", "url"),
    [
        pytest.param(method, url, id=f"{method} {template}")
        for method, template, url in OPERATIONS
        if f"{method} {template}" not in PUBLIC
    ],
)
async def test_a_route_without_a_token_is_401(
    client: httpx.AsyncClient, method: str, url: str
) -> None:
    response = await client.request(method, url)

    assert response.status_code == 401, response.text
    assert response.headers["www-authenticate"] == "Bearer"
