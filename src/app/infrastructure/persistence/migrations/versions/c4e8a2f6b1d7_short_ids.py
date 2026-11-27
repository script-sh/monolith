"""Short ids beside the uuids of playbooks and versions (`/r/<short>`).

Expand only. The column is NOT NULL from the start because its default fills it: adding a column
with a volatile default evaluates it per row, which is the backfill, and a row the previous image
inserts during the rollout (it names no `short_id`) gets one the same way. The function draws from
`gen_random_uuid()` - `pg_strong_random`, a CSPRNG - and rejects bytes of 248 and above, so every
base62 character is equally likely. The new code always supplies its own id; the default stays as
the safety net and goes in a later contract migration.

Rolled back by the downgrade: the columns, their constraints and the function go; nothing else
names them.

Revision ID: c4e8a2f6b1d7
Revises: a9c4e2f7b1d3
"""

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a2f6b1d7"
down_revision: str | None = "a9c4e2f7b1d3"
branch_labels = None
depends_on = None

_FUNCTION = """
CREATE FUNCTION scriptsh_short_id() RETURNS varchar(8)
LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    alphabet constant text :=
        '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';
    drawn bytea;
    picked int;
    result text := '';
BEGIN
    WHILE length(result) < 8 LOOP
        drawn := uuid_send(gen_random_uuid());
        FOR i IN 0..15 LOOP
            -- Bytes 6 and 8 carry the uuid's version and variant bits, which are not random.
            CONTINUE WHEN i = 6 OR i = 8;
            picked := get_byte(drawn, i);
            CONTINUE WHEN picked >= 248;
            result := result || substr(alphabet, picked % 62 + 1, 1);
            EXIT WHEN length(result) = 8;
        END LOOP;
    END LOOP;
    RETURN result;
END
$$
"""

_TABLES = ("playbooks", "playbook_versions")


def upgrade() -> None:
    op.execute(_FUNCTION)
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "short_id",
                sa.String(length=8),
                server_default=sa.text("scriptsh_short_id()"),
                nullable=False,
            ),
        )
        op.create_unique_constraint(f"uq_{table}_short_id", table, ["short_id"])


def downgrade() -> None:
    for table in _TABLES:
        op.drop_constraint(f"uq_{table}_short_id", table, type_="unique")
        op.drop_column(table, "short_id")
    op.execute("DROP FUNCTION scriptsh_short_id()")
