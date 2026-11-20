"""A fifth purpose, dictation, priced per audio minute (VOICE_SPEC X4a, AI_PROVIDERS_SPEC 4e).

Revision ID: c4e8a2d6b9f3
Revises: b7d2e9a4c1f6
"""

import sqlalchemy as sa
from alembic import op

revision: str = "c4e8a2d6b9f3"
down_revision: str | None = "b7d2e9a4c1f6"
branch_labels = None
depends_on = None

ASSIGNMENT_PURPOSES = "purpose IN ('generate', 'explain', 'analyze', 'agent')"
ASSIGNMENT_PURPOSES_WIDE = "purpose IN ('generate', 'explain', 'analyze', 'agent', 'transcribe')"
USAGE_PURPOSES = "purpose IN ('generate', 'explain', 'analyze', 'agent', 'test')"
USAGE_PURPOSES_WIDE = "purpose IN ('generate', 'explain', 'analyze', 'agent', 'test', 'transcribe')"


def upgrade() -> None:
    op.add_column(
        "ai_assignments",
        sa.Column("usd_per_minute", sa.Numeric(precision=10, scale=4), nullable=True),
    )
    op.drop_constraint(op.f("ck_ai_assignments_purpose_known"), "ai_assignments", type_="check")
    op.create_check_constraint(
        op.f("ck_ai_assignments_purpose_known"), "ai_assignments", ASSIGNMENT_PURPOSES_WIDE
    )
    op.create_check_constraint(
        op.f("ck_ai_assignments_usd_per_minute_nonnegative"),
        "ai_assignments",
        "usd_per_minute >= 0",
    )
    op.create_check_constraint(
        op.f("ck_ai_assignments_usd_per_minute_transcribe_only"),
        "ai_assignments",
        "purpose = 'transcribe' OR usd_per_minute IS NULL",
    )
    op.create_check_constraint(
        op.f("ck_ai_assignments_transcribe_priced_per_minute"),
        "ai_assignments",
        "purpose <> 'transcribe' OR (input_usd_per_mtok IS NULL AND output_usd_per_mtok IS NULL)",
    )
    op.add_column("ai_usage", sa.Column("audio_ms", sa.Integer(), nullable=True))
    op.drop_constraint(op.f("ck_ai_usage_purpose_known"), "ai_usage", type_="check")
    op.create_check_constraint(
        op.f("ck_ai_usage_purpose_known"), "ai_usage", USAGE_PURPOSES_WIDE
    )
    op.create_check_constraint(
        op.f("ck_ai_usage_audio_ms_nonnegative"), "ai_usage", "audio_ms >= 0"
    )


def downgrade() -> None:
    op.execute("DELETE FROM ai_assignments WHERE purpose = 'transcribe'")
    op.execute("DELETE FROM ai_reservations WHERE purpose = 'transcribe'")
    op.execute("DELETE FROM ai_usage WHERE purpose = 'transcribe'")
    op.drop_constraint(op.f("ck_ai_usage_audio_ms_nonnegative"), "ai_usage", type_="check")
    op.drop_constraint(op.f("ck_ai_usage_purpose_known"), "ai_usage", type_="check")
    op.create_check_constraint(op.f("ck_ai_usage_purpose_known"), "ai_usage", USAGE_PURPOSES)
    op.drop_column("ai_usage", "audio_ms")
    op.drop_constraint(op.f("ck_ai_assignments_transcribe_priced_per_minute"), "ai_assignments", type_="check"
    )
    op.drop_constraint(op.f("ck_ai_assignments_usd_per_minute_transcribe_only"), "ai_assignments", type_="check"
    )
    op.drop_constraint(op.f("ck_ai_assignments_usd_per_minute_nonnegative"), "ai_assignments", type_="check"
    )
    op.drop_constraint(op.f("ck_ai_assignments_purpose_known"), "ai_assignments", type_="check")
    op.create_check_constraint(
        op.f("ck_ai_assignments_purpose_known"), "ai_assignments", ASSIGNMENT_PURPOSES
    )
    op.drop_column("ai_assignments", "usd_per_minute")
