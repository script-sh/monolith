"""The OSV adapter against a mocked transport (`VULNERABILITIES_SPEC.md` V3)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from src.app.application.common.ports.vulnerability_database import (
    AdvisoryRef,
    VulnerabilityDatabaseUnavailableError,
)
from src.app.domain.packages.advisories import Triple
from src.app.infrastructure.external.osv import OsvClient

BASE = "https://osv.test"
NGINX = Triple("Debian:12", "nginx", "1.22.1-9")
GLIBC = Triple("Debian:12", "glibc", "2.36-9+deb12u14")


@respx.mock
async def test_only_distribution_package_and_version_are_sent_and_answers_keep_their_order() -> (
    None
):
    route = respx.post(f"{BASE}/v1/querybatch").respond(
        json={"results": [{"vulns": [{"id": "DEBIAN-CVE-1", "modified": "m"}]}, {}]}
    )

    found = await OsvClient(f"{BASE}/").affecting([NGINX, GLIBC])

    sent = json.loads(route.calls.last.request.content)
    assert sent == {
        "queries": [
            {"package": {"name": "nginx", "ecosystem": "Debian:12"}, "version": "1.22.1-9"},
            {"package": {"name": "glibc", "ecosystem": "Debian:12"}, "version": "2.36-9+deb12u14"},
        ]
    }
    assert found == [[AdvisoryRef("DEBIAN-CVE-1", "m")], []]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"results": [{}]}),
        httpx.Response(503),
        httpx.Response(200, text="not json"),
    ],
)
@respx.mock
async def test_a_short_or_failed_answer_is_unavailable_never_a_clean_result(
    response: httpx.Response,
) -> None:
    """One answer for two questions must not be read as "the second package is fine"."""
    respx.post(f"{BASE}/v1/querybatch").mock(return_value=response)

    with pytest.raises(VulnerabilityDatabaseUnavailableError):
        await OsvClient(BASE).affecting([NGINX, GLIBC])
