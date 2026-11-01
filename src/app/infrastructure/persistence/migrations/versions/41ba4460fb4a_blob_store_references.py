"""blob store: every row in blobs, then the foreign keys (BLOB_STORE_SPEC R2)

Revision ID: 41ba4460fb4a
Revises: 1e6670ac5b57
Create Date: 2026-11-02 10:00:00.000000

"""

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "41ba4460fb4a"
down_revision: str | None = "1e6670ac5b57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VOLATILE_KEYS = frozenset({"collected_at", "uptime_seconds", "disks"})
BATCH = 500
REFERENCES = (("machines", "facts_hash"), ("compiled_scripts", "content_hash"))

PUT = sa.text(
    "INSERT INTO blobs (hash, size, data) VALUES (:hash, :size, :data) "
    "ON CONFLICT (hash) DO UPDATE SET touched_at = now()"
)


class ScriptHashMismatchError(RuntimeError):
    pass


def canonical_stable(document: dict[str, object]) -> bytes:
    stable = {key: value for key, value in document.items() if key not in VOLATILE_KEYS}
    return json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()


def _scripts(bind: sa.Connection) -> None:
    mismatched = bind.execute(
        sa.text(
            "SELECT version_id FROM compiled_scripts WHERE script IS NOT NULL AND ("
            "encode(sha256(convert_to(script, 'UTF8')), 'hex') <> content_hash "
            "OR octet_length(convert_to(script, 'UTF8')) <> byte_size) LIMIT 5"
        )
    ).all()
    if mismatched:
        raise ScriptHashMismatchError(
            f"compiled scripts whose content_hash is not the hash of their script: "
            f"{[str(row[0]) for row in mismatched]}"
        )
    bind.execute(
        sa.text(
            "INSERT INTO blobs (hash, size, data) "
            "SELECT content_hash, byte_size, convert_to(script, 'UTF8') FROM compiled_scripts "
            "WHERE script IS NOT NULL "
            "ON CONFLICT (hash) DO UPDATE SET touched_at = now()"
        )
    )


def _facts(bind: sa.Connection) -> None:
    after = None
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT id, facts FROM machines WHERE facts IS NOT NULL "
                "AND (CAST(:after AS uuid) IS NULL OR id > CAST(:after AS uuid)) "
                "ORDER BY id LIMIT :batch"
            ),
            {"after": after, "batch": BATCH},
        ).all()
        if not rows:
            break
        for machine_id, document in rows:
            stable = canonical_stable(document)
            digest = hashlib.sha256(stable).hexdigest()
            volatile = {key: value for key, value in document.items() if key in VOLATILE_KEYS}
            bind.execute(PUT, {"hash": digest, "size": len(stable), "data": stable})
            bind.execute(
                sa.text(
                    "UPDATE machines SET facts_hash = :hash, "
                    "facts_volatile = CAST(:volatile AS jsonb) WHERE id = :id"
                ),
                {"hash": digest, "volatile": json.dumps(volatile), "id": machine_id},
            )
        after = str(rows[-1][0])
    bind.execute(
        sa.text("UPDATE machines SET facts_hash = NULL, facts_volatile = NULL WHERE facts IS NULL")
    )
    bind.execute(
        sa.text(
            """
            UPDATE machines SET
                facts_hostname = left(facts ->> 'hostname', 200),
                facts_os_id = left(facts -> 'os' ->> 'id', 64),
                facts_os_version_id = left(facts -> 'os' ->> 'version_id', 64),
                facts_arch = left(facts ->> 'arch', 32)
            WHERE facts IS NOT NULL
            """
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    _scripts(bind)
    _facts(bind)
    for table, column in REFERENCES:
        op.create_index(op.f(f"ix_{table}_{column}"), table, [column])
        op.create_foreign_key(
            op.f(f"fk_{table}_{column}_blobs"),
            table,
            "blobs",
            [column],
            ["hash"],
            ondelete="RESTRICT",
        )
    op.alter_column("compiled_scripts", "script", existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    for table, column in reversed(REFERENCES):
        op.drop_constraint(op.f(f"fk_{table}_{column}_blobs"), table, type_="foreignkey")
        op.drop_index(op.f(f"ix_{table}_{column}"), table_name=table)
    op.execute(
        "UPDATE compiled_scripts c SET script = convert_from(b.data, 'UTF8') "
        "FROM blobs b WHERE c.script IS NULL AND b.hash = c.content_hash"
    )
    op.alter_column("compiled_scripts", "script", existing_type=sa.Text(), nullable=False)
    op.execute(
        "UPDATE machines m SET facts = "
        "CAST(convert_from(b.data, 'UTF8') AS jsonb) || COALESCE(m.facts_volatile, '{}'::jsonb) "
        "FROM blobs b WHERE b.hash = m.facts_hash"
    )
