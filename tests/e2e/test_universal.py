"""Universal playbooks over HTTP (`UNIVERSAL_SPEC.md` U12-U14)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import make_public
from tests.e2e.test_pull import PLAYBOOKS, package, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

BUILD_TOOLS = {
    "payload": {"module": "package", "name": "build-essential", "names": {"apk": "build-base"}}
}


async def test_targets_the_shorthand_and_both_at_once(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)

    universal = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Tools", "targets": ["alpine", "ubuntu"], "steps": [BUILD_TOOLS]},
    )
    shorthand = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Web", "os_target": "debian", "steps": [package("nginx")]},
    )
    both = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "X",
            "targets": ["debian"],
            "os_target": "debian",
            "steps": [package("nginx")],
        },
    )
    neither = await client.post(
        PLAYBOOKS, headers=headers, json={"title": "Any", "steps": [package("nginx")]}
    )

    assert universal.status_code == 201, universal.text
    version = universal.json()["current_version"]
    assert (version["targets"], version["os_target"]) == (["ubuntu", "alpine"], None)
    assert shorthand.json()["current_version"]["targets"] == ["debian"]
    assert shorthand.json()["current_version"]["os_target"] == "debian"
    assert both.status_code == 422
    assert neither.json()["default_targets"] == ["ubuntu", "debian", "alpine"]


async def test_a_name_for_a_family_the_version_does_not_use_is_refused(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)

    refused = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Tools", "targets": ["debian"], "steps": [BUILD_TOOLS]},
    )

    assert refused.status_code == 422
    assert [f["field"] for f in refused.json()["error"]["fields"]] == ["steps.0.names.apk"]


async def test_the_served_script_refuses_a_machine_it_was_not_made_for(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    headers = await sign_in(client)
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={"title": "Tools", "targets": ["alpine", "debian"], "steps": [BUILD_TOOLS]},
    )
    version_id = created.json()["current_version"]["id"]
    await make_public(client, headers, created.json()["id"])

    script = (await bare_client.get(f"/pull/{version_id}")).text

    assert "the playbook runs on %s" in script
    assert '"debian, alpine"' in script


async def test_the_catalog_finds_a_universal_playbook_under_each_of_its_targets(
    client: httpx.AsyncClient, bare_client: httpx.AsyncClient
) -> None:
    headers = await sign_in(client)
    created = await client.post(
        PLAYBOOKS, headers=headers, json={"title": "Any", "steps": [package("curl")]}
    )
    await make_public(client, headers, created.json()["id"])
    await client.put(f"{PLAYBOOKS}/{created.json()['id']}/listing", headers=headers)

    found = {
        target: [
            i["title"]
            for i in (
                await bare_client.get("/api/v1/catalog", params={"os_target": target})
            ).json()["items"]
        ]
        for target in ("ubuntu", "alpine")
    }

    assert found == {"ubuntu": ["Any"], "alpine": ["Any"]}
