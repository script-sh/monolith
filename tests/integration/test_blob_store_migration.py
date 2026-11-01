from __future__ import annotations

import json
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text

from tests.conftest import alembic_config

if TYPE_CHECKING:
    from sqlalchemy import Engine

pytestmark = pytest.mark.integration

BEFORE_BLOBS = "b4e9d2c7a1f3"


def test_a_machine_from_before_the_blob_store_gets_its_summary_columns(
    engine: Engine, migrated_url: str
) -> None:
    config = alembic_config(migrated_url)
    command.downgrade(config, BEFORE_BLOBS)
    workspace_id, machine_id = uuid4(), uuid4()
    document = {
        "schema": 1,
        "hostname": "legacy-web",
        "os": {"id": "debian", "version_id": "12", "pretty_name": ""},
        "arch": "aarch64",
    }
    try:
        with engine.begin() as connection:
            connection.execute(
                text("INSERT INTO workspaces (id, kind, name) VALUES (:id, 'organization', 'Old')"),
                {"id": workspace_id},
            )
            connection.execute(
                text(
                    "INSERT INTO machines (id, workspace_id, name, labels, credential_hash, "
                    "credential_prefix, facts) VALUES (:id, :ws, 'web', '{}', repeat('a', 64), "
                    "'ssmc_aaaaaaa', CAST(:facts AS jsonb))"
                ),
                {"id": machine_id, "ws": workspace_id, "facts": json.dumps(document)},
            )
        command.upgrade(config, "head")

        with engine.connect() as connection:
            summary = connection.execute(
                text(
                    "SELECT facts_hostname, facts_os_id, facts_os_version_id, facts_arch "
                    "FROM machines WHERE id = :id"
                ),
                {"id": machine_id},
            ).one()

        assert tuple(summary) == ("legacy-web", "debian", "12", "aarch64")
    finally:
        command.upgrade(config, "head")
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": workspace_id})
