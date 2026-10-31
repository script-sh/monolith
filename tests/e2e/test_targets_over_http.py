"""One version as three targets over HTTP (`COMPILE_TARGETS_SPEC.md`)."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
import yaml

from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration


def target_path(version_id: str, target: str) -> str:
    return f"/api/v1/versions/{version_id}/targets/{target}"


async def test_bash_is_the_stored_script_and_cloud_init_carries_it_unchanged(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    bash = (await client.get(target_path(version_id, "bash"), headers=headers)).json()
    cloud = (await client.get(target_path(version_id, "cloud-init"), headers=headers)).json()
    pulled = await client.get(f"/pull/{version_id}")

    assert bash["content"] == pulled.text
    assert cloud["ok"] is True
    assert yaml.safe_load(cloud["content"])["write_files"][0]["content"] == pulled.text
    assert hashlib.sha256(pulled.content).hexdigest() in cloud["content"]
    assert cloud["filename"] == "cloud-init-v1.yaml"


async def test_the_dockerfile_is_built_from_the_same_steps(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    answered = await client.get(target_path(version_id, "dockerfile"), headers=headers)

    body = answered.json()
    assert answered.status_code == 200
    assert (body["ok"], body["filename"]) == (True, "Dockerfile")
    assert "FROM ubuntu:24.04" in body["content"]
    assert "# step 1/1: package nginx" in body["content"]


async def test_the_ansible_play_runs_the_same_steps(client: httpx.AsyncClient) -> None:
    """ANSIBLE_TARGET_SPEC A2: the tag Ansible needs is not one a safe YAML loader knows."""
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    answered = await client.get(target_path(version_id, "ansible"), headers=headers)

    body = answered.json()
    assert answered.status_code == 200
    assert (body["ok"], body["filename"], body["media_type"]) == (
        True,
        "playbook-v1.yml",
        "application/yaml",
    )
    assert '- name: !unsafe "[1/1] package nginx"' in body["content"]


async def test_a_step_an_image_cannot_hold_makes_the_dockerfile_unavailable(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Web",
            "os_target": "debian",
            "steps": [
                {"payload": {"module": "package", "name": "nginx"}},
                {"payload": {"module": "service", "name": "nginx", "state": "started"}},
            ],
        },
    )
    version_id = created.json()["current_version"]["id"]

    body = (await client.get(target_path(version_id, "dockerfile"), headers=headers)).json()

    assert (body["ok"], body["content"]) == (False, None)
    assert [(f["field"], f["code"]) for f in body["findings"]] == [("steps.1", "not_in_an_image")]


async def test_targets_are_the_owners_and_the_list_is_closed(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    _, version_id = await publish(client, owner)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")

    theirs = await client.get(target_path(version_id, "bash"), headers=stranger)
    unknown = await client.get(target_path(version_id, "kubernetes"), headers=owner)

    assert theirs.status_code == 403
    assert unknown.status_code == 422
