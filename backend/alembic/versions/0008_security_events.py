"""Security events (spec 012, FR-GRD-09).

Revision ID: 0008_security_events
Revises: 0007_conversations
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0008_security_events"
down_revision: str | None = "0007_conversations"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "security_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid()),
        sa.Column("conversation_id", sa.Uuid()),
        sa.Column("rail", sa.String(32), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "refs", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("message_hash", sa.String(64)),
        sa.Column("excerpt", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_security_events_tenant_created", "security_events", ["tenant_id", "created_at", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_security_events_tenant_created", table_name="security_events")
    op.drop_table("security_events")
