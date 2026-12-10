"""Chunk index state (spec 004, FR-CHK-07).

New table only; downgrade drops it (no data outside this table is touched).

Revision ID: 0005_chunk_index
Revises: 0004_gdrive_sync
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0005_chunk_index"
down_revision: str | None = "0004_gdrive_sync"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "chunk_index_state",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("indexed_version_id", sa.Uuid()),
        sa.Column("indexed_version", sa.Integer()),
        sa.Column("target_version_id", sa.Uuid()),
        sa.Column("chunk_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'indexing', 'indexed', 'failed')",
            name="ck_chunk_index_state_status",
        ),
        sa.CheckConstraint("chunk_count >= 0", name="ck_chunk_index_state_chunk_count"),
        sa.CheckConstraint("attempts >= 0", name="ck_chunk_index_state_attempts"),
    )
    op.create_index("ix_chunk_index_state_tenant_id", "chunk_index_state", ["tenant_id"])


def downgrade() -> None:
    op.drop_index("ix_chunk_index_state_tenant_id", table_name="chunk_index_state")
    op.drop_table("chunk_index_state")
