"""GraphRAG switch, extraction cache and state (spec 019).

Revision ID: 0016_graphrag
Revises: 0015_data_tables
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from alembic import op

revision: str = "0016_graphrag"
down_revision: str | None = "0015_data_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _updated_at() -> sa.Column[sa.DateTime]:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "graph_departments",
        sa.Column("department_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("cleared", sa.Boolean(), nullable=False),
        _updated_at(),
    )
    op.create_table(
        "graph_extracts",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("text_hash", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("failed", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "graph_index_state",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column("passages_hash", sa.String(64), nullable=False),
        sa.Column("chunks_at", sa.DateTime(timezone=True)),
        sa.Column("department_ids", ARRAY(sa.Uuid()), nullable=False),
        sa.Column("classification", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("chunks_total", sa.Integer(), nullable=False),
        sa.Column("chunks_done", sa.Integer(), nullable=False),
        sa.Column("chunks_failed", sa.Integer(), nullable=False),
        sa.Column("chunks_skipped", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        _updated_at(),
        sa.CheckConstraint(
            "status IN ('indexed', 'pending', 'failed')", name="ck_graph_index_state_status"
        ),
    )


def downgrade() -> None:
    op.drop_table("graph_index_state")
    op.drop_table("graph_extracts")
    op.drop_table("graph_departments")
