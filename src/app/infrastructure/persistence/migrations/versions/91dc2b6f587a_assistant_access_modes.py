import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "91dc2b6f587a"
down_revision = "c4e8a2f6b1d7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("required_labels", JSONB(), nullable=True))
    op.add_column(
        "wakeups", sa.Column("message_seq", sa.BigInteger(), nullable=True), schema="assistant"
    )
    op.add_column(
        "wakeups",
        sa.Column("first_message_seq", sa.BigInteger(), nullable=True),
        schema="assistant",
    )
    op.execute(
        "UPDATE assistant.wakeups w SET message_seq = ("
        "SELECT max(p.seq) FROM assistant.messages p WHERE p.session_id = w.session_id "
        "AND p.role = 'person') WHERE w.state IN ('queued', 'running')"
    )
    op.drop_index("uq_wakeups_queued", table_name="wakeups", schema="assistant")
    op.create_index(
        "ix_wakeups_queued",
        "wakeups",
        ["session_id", "message_seq"],
        postgresql_where=sa.text("state = 'queued'"),
        schema="assistant",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE jobs SET state = 'cancelled', finished_at = now() "
        "WHERE required_labels IS NOT NULL AND state IN ('queued', 'running')"
    )
    op.drop_column("jobs", "required_labels")
    op.drop_index("ix_wakeups_queued", table_name="wakeups", schema="assistant")
    op.execute(
        "UPDATE assistant.wakeups w SET state = 'done' WHERE w.state = 'queued' "
        "AND EXISTS (SELECT 1 FROM assistant.wakeups q WHERE q.session_id = w.session_id "
        "AND q.state = 'queued' AND (COALESCE(q.message_seq, 0), q.id) "
        "> (COALESCE(w.message_seq, 0), w.id))"
    )
    op.create_index(
        "uq_wakeups_queued",
        "wakeups",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("state = 'queued'"),
        schema="assistant",
    )
    op.drop_column("wakeups", "first_message_seq", schema="assistant")
    op.drop_column("wakeups", "message_seq", schema="assistant")
