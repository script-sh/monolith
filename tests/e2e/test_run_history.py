"""Runs reporting back over HTTP, and their owner reading them (`RUN_HISTORY_SPEC.md`)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from src.app.application.playbooks.use_cases.run_history import REPORTS_PER_ADDRESS
from tests.e2e.test_access_tokens import bearer, new_token, private_playbook, sql
from tests.e2e.test_pull import PLAYBOOKS, publish, sign_in

if TYPE_CHECKING:
    import httpx

pytestmark = pytest.mark.integration

FAILED = "status=failed&step=1&total=1&exit=100&seconds=12&os=debian-12"
OK = "status=ok&step=1&total=1&exit=0&seconds=3&os=ubuntu-24.04"


def report(version_id: str, query: str) -> str:
    return f"/pull/{version_id}/runs?{query}"


async def test_a_report_lands_and_its_owner_reads_it_newest_first(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)

    first = await client.post(report(version_id, FAILED))
    second = await client.post(report(version_id, OK))
    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/runs", headers=headers)

    assert (first.status_code, first.content) == (204, b"")
    assert second.status_code == 204
    items = listed.json()["items"]
    assert [(run["status"], run["exit_code"], run["os"]) for run in items] == [
        ("ok", 0, "ubuntu-24.04"),
        ("failed", 100, "debian-12"),
    ]
    assert items[0]["version_number"] == 1
    assert items[0]["client_ip"] is not None


async def test_a_private_playbook_takes_reports_only_with_its_owners_token(
    client: httpx.AsyncClient,
) -> None:
    owner = await sign_in(client)
    playbook_id, version_id = await private_playbook(client, owner)
    token = (await new_token(client, owner))["token"]

    anonymous = await client.post(report(version_id, OK))
    with_token = await client.post(report(version_id, OK), headers=bearer(token))
    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/runs", headers=owner)

    assert anonymous.status_code == 404
    assert anonymous.text == "# script.sh: no script at this address.\n"
    assert with_token.status_code == 204
    assert len(listed.json()["items"]) == 1


@pytest.mark.parametrize(
    "query",
    [
        "status=ok&step=1&total=1&exit=3&seconds=1",
        "status=failed&step=2&total=1&exit=1&seconds=1",
        "status=maybe&step=1&total=1&exit=0&seconds=1",
        "status=ok&step=1&total=1&exit=0&seconds=1&os=Ubuntu%2024",
        "status=ok&step=1&total=1&exit=0",
        "status=ok&step=x&total=1&exit=0&seconds=1",
        "status=drift&step=3&total=3&exit=0&seconds=1&drifted=2",
        "status=clean&step=3&total=3&exit=3&seconds=1",
        "status=drift&step=3&total=3&exit=3&seconds=1&drifted=",
        "status=ok&step=1&total=1&exit=0&seconds=1&drifted=1",
        "status=drift&step=3&total=3&exit=3&seconds=1&drifted=4",
        "status=drift&step=3&total=3&exit=3&seconds=1&drifted=3,1",
    ],
)
async def test_a_malformed_report_is_a_commented_400_and_stores_nothing(
    client: httpx.AsyncClient, migrated_url: str, query: str
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    answered = await client.post(report(version_id, query))

    assert answered.status_code == 400
    assert answered.text.startswith("# script.sh:")
    assert await sql(migrated_url, "SELECT count(*) FROM version_runs") == [(0,)]


async def test_a_check_lands_with_the_steps_it_found(client: httpx.AsyncClient) -> None:
    """DRIFT_SPEC D5."""
    headers = await sign_in(client)
    playbook_id, version_id = await publish(client, headers)

    landed = await client.post(
        report(
            version_id,
            "status=drift&step=3&total=3&exit=3&seconds=2&os=debian-12&drifted=2,3&unchecked=1",
        )
    )
    listed = await client.get(f"{PLAYBOOKS}/{playbook_id}/runs", headers=headers)

    assert landed.status_code == 204, landed.text
    (run,) = listed.json()["items"]
    assert (run["status"], run["drifted"], run["unchecked"]) == ("drift", [2, 3], [1])


async def test_reports_are_bounded_per_address(client: httpx.AsyncClient) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)
    for _ in range(REPORTS_PER_ADDRESS):
        assert (await client.post(report(version_id, OK))).status_code == 204

    refused = await client.post(report(version_id, OK))

    assert refused.status_code == 429
    assert refused.text.startswith("# script.sh: too many reports")


async def test_unknown_versions_and_other_methods_answer_in_comments(
    client: httpx.AsyncClient,
) -> None:
    headers = await sign_in(client)
    _, version_id = await publish(client, headers)

    unknown = await client.post(report("00000000-0000-4000-8000-000000000000", OK))
    garbled = await client.post(report("not-a-uuid", OK))
    fetched = await client.get(report(version_id, OK))

    assert (unknown.status_code, garbled.status_code, fetched.status_code) == (404, 400, 405)
    assert all(r.text.startswith("# script.sh:") for r in (unknown, garbled, fetched))


async def test_only_the_owner_reads_the_runs(client: httpx.AsyncClient) -> None:
    owner = await sign_in(client)
    playbook_id, _ = await publish(client, owner)
    stranger = await sign_in(client, email="stranger@example.com", username="stranger")

    assert (
        await client.get(f"{PLAYBOOKS}/{playbook_id}/runs", headers=stranger)
    ).status_code == 403
