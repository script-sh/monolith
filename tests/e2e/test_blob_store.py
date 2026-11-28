"""`BLOB_STORE_SPEC.md` over HTTP and against the real schema: scripts and facts live in blobs."""

from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from alembic import command
from sqlalchemy import Engine, event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.app.application.fleet.use_cases import facts_document
from src.app.domain.fleet.facts import canonical_bytes, stable_part
from src.app.infrastructure.blobs.postgres_blob_sweep import (
    KEY_PENDING,
    REFERENCES,
    PostgresBlobSweep,
)
from tests.conftest import alembic_config
from tests.e2e.conftest import make_public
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
EXPAND = "1e6670ac5b57"
GRACE = timedelta(days=1)


async def enrolled(
    client: httpx.AsyncClient, token: str, name: str, sent: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(
        ENROL, headers=bearer(token), json={"name": name, "labels": [], "facts": sent}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def one_machine(
    client: httpx.AsyncClient, mailbox: Mailbox, sent: dict[str, Any]
) -> tuple[dict[str, str], str, dict[str, Any]]:
    owner, workspace = await team(client, mailbox)
    token = await machine_token(client, owner, workspace)
    return owner, workspace, await enrolled(client, token["token"], "web-1", sent)


async def greeting_version(client: httpx.AsyncClient) -> str:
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
    await make_public(client, headers, created.json()["id"])
    version_id: str = created.json()["current_version"]["id"]
    return version_id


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


async def migrate(migrated_url: str, revision: str) -> None:
    config = alembic_config(migrated_url)
    step = command.upgrade if revision == "head" else command.downgrade
    await asyncio.to_thread(step, config, revision)


async def old_blob(migrated_url: str, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    await sql(
        migrated_url,
        "INSERT INTO blobs (hash, size, data, touched_at) VALUES "
        f"('{digest}', {len(data)}, '\\x{data.hex()}', now() - interval '2 days')",
    )
    return digest


async def sweep(migrated_url: str) -> int:
    engine = create_async_engine(migrated_url)
    try:
        return await PostgresBlobSweep(async_sessionmaker(engine)).sweep(GRACE)
    finally:
        await engine.dispose()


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


async def test_a_script_is_served_from_its_blob_with_the_same_bytes_and_etag(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    version_id = await greeting_version(client)

    pulled = await client.get(f"/pull/{version_id}")
    digest = pulled.headers["etag"].strip('"')
    unchanged = await client.get(f"/pull/{version_id}", headers={"If-None-Match": f'"{digest}"'})

    assert GREETING in pulled.text
    assert await blob(migrated_url, digest) == pulled.content
    assert hashlib.sha256(pulled.content).hexdigest() == digest
    assert unchanged.status_code == 304


async def test_volatile_changes_write_no_blob_and_still_reach_the_reader(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    sent = facts(collected_at="2026-11-01T12:00:00Z", uptime_seconds=10)
    owner, _, machine = await one_machine(client, mailbox, sent)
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


async def test_reading_and_relabelling_both_answer_the_facts_sent(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    sent = facts(disks=[{"mount": "/", "size_mb": 100, "free_mb": 40}], uptime_seconds=3)
    owner, _, machine = await one_machine(client, mailbox, sent)
    path = f"/api/v1/machines/{machine['machine_id']}"

    read = (await client.get(path, headers=owner)).json()
    relabelled = (await client.patch(path, headers=owner, json={"labels": ["role=web"]})).json()

    assert read["facts"] == facts_document(sent).document
    assert relabelled["facts"] == facts_document(sent).document


async def test_the_list_and_the_heartbeat_never_load_a_facts_document(
    client: httpx.AsyncClient, mailbox: Mailbox, statements: list[str]
) -> None:
    owner, workspace, machine = await one_machine(client, mailbox, facts())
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


async def test_the_downgrade_refills_and_the_backfill_rebuilds_what_r1_left(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    sent = facts(uptime_seconds=42)
    owner, _, machine = await one_machine(client, mailbox, sent)
    version_id = await greeting_version(client)
    pulled = await client.get(f"/pull/{version_id}")
    machine_id = machine["machine_id"]
    try:
        await migrate(migrated_url, EXPAND)
        [(refilled_facts,)] = await sql(
            migrated_url, f"SELECT facts FROM machines WHERE id = '{machine_id}'"
        )
        [(refilled_script,)] = await sql(
            migrated_url,
            f"SELECT script FROM compiled_scripts WHERE version_id = '{version_id}'",
        )
        await sql(
            migrated_url,
            "UPDATE machines SET facts_hash = repeat('0', 64), facts_volatile = NULL, "
            f"facts_hostname = NULL WHERE id = '{machine_id}'",
        )
    finally:
        await migrate(migrated_url, "head")
    digest, volatile = await stored_facts(migrated_url, machine_id)
    [(hostname,)] = await sql(
        migrated_url, f"SELECT facts_hostname FROM machines WHERE id = '{machine_id}'"
    )
    detail = (await client.get(f"/api/v1/machines/{machine_id}", headers=owner)).json()

    assert refilled_facts == facts_document(sent).document
    assert refilled_script == pulled.text
    assert digest == facts_document(sent).digest
    assert volatile == facts_document(sent).volatile
    assert hostname == "web-1"
    assert detail["facts"] == facts_document(sent).document


async def test_the_backfill_refuses_a_script_its_hash_does_not_describe(
    client: httpx.AsyncClient, migrated_url: str
) -> None:
    version_id = await greeting_version(client)
    try:
        await migrate(migrated_url, EXPAND)
        await sql(
            migrated_url,
            f"UPDATE compiled_scripts SET script = script || ' ' WHERE version_id = '{version_id}'",
        )
        with pytest.raises(Exception, match="content_hash is not the hash"):
            await migrate(migrated_url, "head")
    finally:
        await sql(
            migrated_url,
            "UPDATE compiled_scripts SET script = rtrim(script, ' ') "
            f"WHERE version_id = '{version_id}'",
        )
        await migrate(migrated_url, "head")


async def test_the_sweep_deletes_only_what_is_old_and_unreferenced(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    _, _, machine = await one_machine(client, mailbox, facts(hostname="kept"))
    referenced, _ = await stored_facts(migrated_url, machine["machine_id"])
    await sql(
        migrated_url,
        f"UPDATE blobs SET touched_at = now() - interval '2 days' WHERE hash = '{referenced}'",
    )
    orphan = await old_blob(migrated_url, b"an old orphan")
    fresh = hashlib.sha256(b"a fresh orphan").hexdigest()
    await sql(
        migrated_url,
        f"INSERT INTO blobs (hash, size, data) VALUES ('{fresh}', 14, 'a fresh orphan')",
    )

    await sweep(migrated_url)

    assert await blob(migrated_url, orphan) is None
    assert await blob(migrated_url, referenced) is not None
    assert await blob(migrated_url, fresh) is not None


async def test_the_sweep_names_every_foreign_key_to_blobs(migrated_url: str) -> None:
    rows = await sql(
        migrated_url,
        "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
        "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY(c.conkey) "
        "WHERE c.contype = 'f' AND c.confrelid = 'blobs'::regclass",
    )

    assert {(str(table), str(column)) for table, column in rows} == set(REFERENCES) - KEY_PENDING


async def test_a_put_before_the_sweep_keeps_its_blob(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    _, _, machine = await one_machine(client, mailbox, facts())
    data = canonical_bytes(stable_part(facts_document(facts(hostname="claimed")).document))
    digest = await old_blob(migrated_url, data)
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as writer:
            await writer.execute(
                text(
                    "INSERT INTO blobs (hash, size, data) VALUES (:h, :s, :d) "
                    "ON CONFLICT (hash) DO UPDATE SET touched_at = now()"
                ),
                {"h": digest, "s": len(data), "d": data},
            )
            await sweep(migrated_url)
            await writer.execute(
                text("UPDATE machines SET facts_hash = :h WHERE id = :id"),
                {"h": digest, "id": machine["machine_id"]},
            )
            await writer.commit()
    finally:
        await engine.dispose()

    assert await blob(migrated_url, digest) == data


async def test_a_sweep_before_the_put_lets_the_writer_insert_afresh(
    client: httpx.AsyncClient, mailbox: Mailbox, migrated_url: str
) -> None:
    _, _, machine = await one_machine(client, mailbox, facts())
    data = canonical_bytes(stable_part(facts_document(facts(hostname="swept")).document))
    digest = await old_blob(migrated_url, data)
    engine = create_async_engine(migrated_url)
    try:
        async with engine.connect() as sweeper, engine.connect() as writer:
            await sweeper.execute(text("DELETE FROM blobs WHERE hash = :h"), {"h": digest})

            async def write() -> None:
                await writer.execute(
                    text(
                        "INSERT INTO blobs (hash, size, data) VALUES (:h, :s, :d) "
                        "ON CONFLICT (hash) DO UPDATE SET touched_at = now()"
                    ),
                    {"h": digest, "s": len(data), "d": data},
                )
                await writer.execute(
                    text("UPDATE machines SET facts_hash = :h WHERE id = :id"),
                    {"h": digest, "id": machine["machine_id"]},
                )
                await writer.commit()

            waiting = asyncio.create_task(write())
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await sweeper.commit()
            await waiting
    finally:
        await engine.dispose()

    assert await blob(migrated_url, digest) == data
