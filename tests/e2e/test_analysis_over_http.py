"""The advisory analysis over HTTP, scheduled by the publish itself (`ANALYSIS_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.e2e.conftest import run_queued
from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

pytestmark = pytest.mark.integration


def analysis_path(version_id: str) -> str:
    return f"/api/v1/versions/{version_id}/analysis"


async def test_a_publish_is_analysed_by_the_worker_without_being_asked(
    generating: httpx.AsyncClient, generating_app: FastAPI
) -> None:
    headers = await sign_in(generating)
    created = await generating.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Risky",
            "os_target": "ubuntu",
            "steps": [{"payload": {"module": "raw_shell", "script": "ufw disable"}}],
        },
    )
    version_id = created.json()["current_version"]["id"]
    before = (await generating.get(analysis_path(version_id), headers=headers)).json()

    assert await run_queued(generating_app) == 1
    analysis = (await generating.get(analysis_path(version_id), headers=headers)).json()
    again = await generating.post(analysis_path(version_id), headers=headers)

    assert before["status"] in {"none", "pending"}
    assert analysis["status"] == "completed"
    assert analysis["verdict"] == "high"
    assert [(f["step_index"], f["category"]) for f in analysis["findings"]] == [(0, "network")]
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "analysis_not_retryable"


async def test_the_analysis_is_the_owners(generating: httpx.AsyncClient) -> None:
    owner = await sign_in(generating)
    _, version_id = await publish(generating, owner)
    stranger = await sign_in(generating, email="stranger@example.com", username="stranger")

    assert (await generating.get(analysis_path(version_id), headers=stranger)).status_code == 403


async def test_without_an_analyzer_nothing_is_scheduled_and_it_says_so(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    analysis = (await client.get(analysis_path(version_id), headers=headers)).json()

    assert analysis["status"] == "unavailable"
    assert analysis["findings"] == []
