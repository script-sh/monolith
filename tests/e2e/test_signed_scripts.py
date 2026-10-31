"""Signatures over HTTP (`SIGNED_SCRIPTS_SPEC.md`)."""

from __future__ import annotations

import hashlib
from base64 import b64decode
from typing import TYPE_CHECKING

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from src.app.bootstrap import create_app
from src.app.core.config.settings import SigningSettings
from tests.conftest import settings_for
from tests.e2e.test_policies import limit, owner_and_team
from tests.e2e.test_pull import PLAYBOOKS, assert_is_commented, publish, sign_in
from tests.e2e.test_workspaces import team_playbook

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

SEED = "11" * 32
SIGNING_KEY = "/api/v1/signing-key"


@pytest.fixture
async def signing(
    app: FastAPI, migrated_url: str, redis_endpoint: tuple[str, int]
) -> AsyncIterator[httpx.AsyncClient]:
    """Depends on `app` for its truncation and flush, then builds one that signs."""
    host, port = redis_endpoint
    settings = settings_for(migrated_url, redis_host=host, redis_port=port)
    configured = create_app(
        settings.model_copy(update={"signing": SigningSettings(_env_file=None, SIGNING_KEY=SEED)})
    )
    async with (
        configured.router.lifespan_context(configured),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=configured), base_url="https://testserver"
        ) as opened,
    ):
        yield opened


def verifies(public_key: str, script: bytes, minisig: str) -> bool:
    """The signature line checked against the published key, without minisign: the shell layer
    runs the real one."""
    key = b64decode(public_key)[10:]
    line = b64decode(minisig.splitlines()[1])
    try:
        Ed25519PublicKey.from_public_bytes(key).verify(line[10:], hashlib.blake2b(script).digest())
    except Exception:
        return False
    return True


async def test_a_signature_matches_the_served_bytes_and_names_its_version(
    signing: httpx.AsyncClient,
) -> None:
    headers = await sign_in(signing)
    _, version_id = await publish(signing, headers)

    key = (await signing.get(SIGNING_KEY)).json()
    script = await signing.get(f"/pull/{version_id}")
    first = await signing.get(f"/pull/{version_id}/signature")
    second = await signing.get(f"/pull/{version_id}/signature")

    assert key["enabled"] is True
    assert first.status_code == 200, first.text
    assert first.text == second.text
    assert verifies(key["public_key"], script.content, first.text)
    assert not verifies(key["public_key"], script.content + b"\n", first.text)
    sha = hashlib.sha256(script.content).hexdigest()
    assert f"trusted comment: script.sh version={version_id} sha256={sha}" in first.text


async def test_a_private_signature_is_the_plain_404(signing: httpx.AsyncClient) -> None:
    headers = await sign_in(signing)
    playbook_id, version_id = await publish(signing, headers)
    await signing.patch(
        f"{PLAYBOOKS}/{playbook_id}/access", headers=headers, json={"visibility": "private"}
    )

    hidden = await signing.get(f"/pull/{version_id}/signature")
    missing = await signing.get("/pull/00000000-0000-0000-0000-000000000000/signature")

    assert hidden.status_code == missing.status_code == 404
    assert hidden.text == missing.text
    assert_is_commented(hidden)


async def test_the_signature_of_a_one_time_link_spends_nothing(
    signing: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner, team = await owner_and_team(signing, mailbox)
    _, version_id = await team_playbook(signing, owner, team, private=False)
    assert (await limit(signing, owner, version_id, max_pulls=1)).status_code == 200

    for _ in range(3):
        assert (await signing.get(f"/pull/{version_id}/signature")).status_code == 200
    assert (await signing.get(f"/pull/{version_id}")).status_code == 200
    after = await signing.get(f"/pull/{version_id}/signature")

    assert after.status_code == 410
    assert_is_commented(after)


async def test_without_a_key_nothing_is_signed(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    key = (await client.get(SIGNING_KEY)).json()
    refused = await client.get(f"/pull/{version_id}/signature")

    assert key == {"enabled": False, "key_id": None, "public_key": None}
    assert refused.status_code == 404
    assert refused.text == "# script.sh: this server does not sign scripts.\n"
