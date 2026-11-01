"""`BLOB_STORE_SPEC.md` R1 over HTTP: scripts and facts move into blobs without anyone noticing."""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import Engine, event

from src.app.application.fleet.use_cases import facts_document
from src.app.domain.fleet.facts import canonical_bytes, stable_part
from tests.e2e.test_access_tokens import bearer, sql
from tests.e2e.test_fleet import ENROL, HEARTBEAT, facts, team
from tests.e2e.test_machines import machine_token
from tests.e2e.test_pull import PLAYBOOKS, sign_in

if TYPE_CHECKING:
    from collections.abc import Iterator

    import httpx

    from tests.e2e.conftest import Mailbox

pytestmark = pytest.mark.integration

GREETING = "Привет, мир ✓ — naïve café"
DOCUMENT_COLUMN = re.compile(r"machines\.facts\b(?!_)")


async def enrolled(
    client: httpx.AsyncClient, token: str, name: str, sent: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(
        ENROL, headers=bearer(token), json={"name": name, "labels": [], "facts": sent}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def stored_facts(migrated_url: str, machine_id: str) -> tuple[str, dict[str, Any]]:
    [(digest, volatile)] = await sql(
        migrated_url,
        f"SELECT facts_hash, facts_volatile FROM machines WHERE id = '{machine_id}'",
    )
    assert isinstance(digest, str)
    assert isinstance(volatile, dict)
    return digest, volatile


async def blob(migrated_url: str, digest: str) -> bytes | None:
    rows = await sql(migrated_url, f"SELECT data FROM blobs WHERE hash = '{digest}'")
    if not rows:
        return None
    data = rows[0][0]
    assert isinstance(data, bytes)
    return data


@pytest.fixture
def statements() -> Iterator[list[str]]:
    seen: list[str] = []

    def record(_c: object, _cur: object, statement: str, *_: object) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", record)


async def test_a_script_serves_the_same_bytes_and_etag_from_the_blob_and_from_the_column(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    headers = await sign_in(client)
    created = await client.post(
        PLAYBOOKS,
        headers=headers,
        json={
            "title": "Greeting",
            "steps": [{"payload": {"module": "file", "path": "/etc/motd", "content": GREETING}}],
        },
    )
    assert created.status_code == 201, created.text
    version_id = created.json()["current_version"]["id"]

    from_blob = await client.get(f"/pull/{version_id}")
    digest = from_blob.headers["etag"].strip('"')
    stored = await blob(migrated_url, digest)
    await sql(migrated_url, f"DELETE FROM blobs WHERE hash = '{digest}'")
    from_column = await client.get(f"/pull/{version_id}")
    unchanged = await client.get(
        f"/pull/{version_id}", headers={"If-None-Match": from_blob.headers["etag"]}
    )

    assert GREETING in from_blob.text
    assert stored == from_blob.content
    assert hashlib.sha256(from_blob.content).hexdigest() == digest
    assert (from_column.content, from_column.headers["etag"]) == (
        from_blob.content,
        from_blob.headers["etag"],
    )
    assert unchanged.status_code == 304


async def test_volatile_changes_write_no_blob_and_still_reach_the_reader(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    sent = facts(collected_at="2026-11-01T12:00:00Z", uptime_seconds=10)
    machine = await enrolled(client, token["token"], "web-1", sent)
    digest, _ = await stored_facts(migrated_url, machine["machine_id"])
    blobs_before = await sql(migrated_url, "SELECT hash FROM blobs")

    later = facts(
        collected_at="2026-11-01T18:00:00Z",
        uptime_seconds=21_610,
        disks=[{"mount": "/", "size_mb": 100, "free_mb": 7}],
    )
    beat = await client.post(
        HEARTBEAT, headers=bearer(machine["credential"]), json={"facts": later}
    )
    digest_after, volatile = await stored_facts(migrated_url, machine["machine_id"])
    detail = (await client.get(f"/api/v1/machines/{machine['machine_id']}", headers=owner)).json()

    assert beat.status_code == 204, beat.text
    assert digest_after == digest
    assert await sql(migrated_url, "SELECT hash FROM blobs") == blobs_before
    assert volatile["uptime_seconds"] == 21_610
    assert detail["facts"] == facts_document(later).document
    stored = await blob(migrated_url, digest)
    assert stored == canonical_bytes(stable_part(facts_document(sent).document))
    assert stored is not None
    assert hashlib.sha256(stored).hexdigest() == digest


async def test_two_machines_with_identical_facts_share_one_blob(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    same = facts(hostname="twin")
    first = await enrolled(client, token["token"], "twin-a", same)
    second = await enrolled(client, token["token"], "twin-b", {**same, "uptime_seconds": 5})

    first_digest, _ = await stored_facts(migrated_url, first["machine_id"])
    second_digest, _ = await stored_facts(migrated_url, second["machine_id"])

    assert first_digest == second_digest
    assert await blob(migrated_url, first_digest) is not None


async def test_reading_and_relabelling_answer_the_facts_sent_or_the_old_column(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    sent = facts(disks=[{"mount": "/", "size_mb": 100, "free_mb": 40}], uptime_seconds=3)
    machine = await enrolled(client, token["token"], "web-1", sent)
    path = f"/api/v1/machines/{machine['machine_id']}"

    read = (await client.get(path, headers=owner)).json()
    relabelled = (await client.patch(path, headers=owner, json={"labels": ["role=web"]})).json()
    await sql(
        migrated_url,
        "UPDATE machines SET facts_hash = repeat('0', 64), facts = jsonb_set(facts, "
        f"'{{hostname}}', '\"legacy\"') WHERE id = '{machine['machine_id']}'",
    )
    legacy = (await client.get(path, headers=owner)).json()

    assert read["facts"] == facts_document(sent).document
    assert relabelled["facts"] == facts_document(sent).document
    assert legacy["facts"]["hostname"] == "legacy"


async def test_the_list_and_the_heartbeat_never_load_a_facts_document(
    client: httpx.AsyncClient, mailbox: Mailbox, statements: list[str]
) -> None:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    machine = await enrolled(client, token["token"], "web-1", facts())
    statements.clear()

    beat = await client.post(
        HEARTBEAT,
        headers=bearer(machine["credential"]),
        json={"facts": facts(uptime_seconds=99)},
    )
    listed = await client.get(f"/api/v1/workspaces/{workspace}/machines", headers=owner)

    reads = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert beat.status_code == 204, beat.text
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"][0]["os"] == "debian 12"
    assert [s for s in reads if DOCUMENT_COLUMN.search(s) or "blobs" in s] == []
