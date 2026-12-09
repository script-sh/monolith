import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "b7e3d9a1c4f8"
down_revision = "91dc2b6f587a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE jobs SET state = 'cancelled', finished_at = now() "
        "WHERE required_labels IS NOT NULL AND state IN ('queued', 'running')"
    )
    op.drop_column("jobs", "required_labels")
    op.execute(
        "UPDATE assistant.messages SET body = (body - 'access_mode') || CASE "
        "WHEN body ->> 'access_mode' = 'read' THEN '{\"mode\": \"ask\"}'::jsonb "
        "ELSE '{}'::jsonb END "
        "WHERE role = 'person' AND body ? 'access_mode'"
    )


def downgrade() -> None:
    op.add_column("jobs", sa.Column("required_labels", JSONB(), nullable=True))
    op.execute(
        "UPDATE assistant.messages SET body = (body - 'mode' - 'targets') || CASE "
        "WHEN body ->> 'mode' = 'ask' THEN '{\"access_mode\": \"read\"}'::jsonb "
        "ELSE '{}'::jsonb END "
        "WHERE role = 'person' AND (body ? 'mode' OR body ? 'targets')"
    )
