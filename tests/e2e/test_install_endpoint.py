"""`GET /install.sh` over HTTP (ONBOARDING_PLAN O0b): a shell reads it, so it is never JSON."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
import pytest

from src.app.bootstrap import create_app
from src.app.core.config.settings import CliReleaseSettings, SigningSettings
from src.app.infrastructure.security.minisign import MinisignSigner
from tests.conftest import settings_for
from tests.e2e.test_pull import assert_is_commented

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from contextlib import AbstractAsyncContextManager

    from fastapi import FastAPI

pytestmark = pytest.mark.integration

SEED = "11" * 32
RELEASE = {
    "CLI_VERSION": "v1.2.3",
    "CLI_SHA256_LINUX_AMD64": "A" * 64,
    "CLI_SHA256_LINUX_ARM64": "b" * 64,
    "PUBLIC_API_ORIGIN": "https://api.example.com/",
}


type Client = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


@pytest.fixture
def configured(app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]) -> Client:
    """Depends on `app` for its truncation and flush, then builds one per configuration."""
    host, port = redis_endpoint
    base = settings_for(migrated_url, redis_host=host, redis_port=port)

    @asynccontextmanager
    async def build(*, release: dict[str, str], signing: bool) -> AsyncIterator[httpx.AsyncClient]:
        built = create_app(
            base.model_copy(
                update={
                    "cli_release": CliReleaseSettings.model_validate(release),
                    "signing": SigningSettings(_env_file=None, SIGNING_KEY=SEED if signing else ""),
                }
            )
        )
        async with (
            built.router.lifespan_context(built),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=built), base_url="https://testserver"
            ) as opened,
        ):
            yield opened

    return build


async def test_unset_release_origin_or_signing_is_a_commented_404(
    configured: Client,
) -> None:
    without_origin = {name: value for name, value in RELEASE.items() if name != "PUBLIC_API_ORIGIN"}
    async with configured(release={}, signing=True) as client:
        unset = await client.get("/install.sh")
    async with configured(release=without_origin, signing=True) as client:
        no_origin = await client.get("/install.sh")
    async with configured(release=RELEASE, signing=False) as client:
        unsigned = await client.get("/install.sh")

    for answered in (unset, no_origin, unsigned):
        assert answered.status_code == 404
        assert_is_commented(answered)
        assert "not configured" in answered.text


async def test_the_script_names_the_configured_origin_its_key_and_the_pinned_release(
    configured: Client,
) -> None:
    """The origin is the setting, whatever the request said: an allowed host with another port, or
    a forwarded scheme, must not become the address the agent sends its token to."""
    async with configured(release=RELEASE, signing=True) as client:
        served = await client.get(
            "/install.sh",
            headers={"Host": "testserver:8443", "X-Forwarded-Proto": "http"},
        )
        posted = await client.post("/install.sh")

    assert served.status_code == 200
    assert served.headers["content-type"].startswith("text/x-shellscript")
    assert served.headers["cache-control"] == "no-store"
    assert "scriptsh_server='https://api.example.com'" in served.text
    assert "testserver" not in served.text
    assert (
        f"scriptsh_key_id='{MinisignSigner(bytes.fromhex(SEED)).public_key().key_id}'"
        in served.text
    )
    assert "scriptsh_version='1.2.3'" in served.text
    assert f"sha256_amd64='{'a' * 64}'" in served.text
    assert posted.status_code == 405
    assert_is_commented(posted)
