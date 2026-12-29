"""Typed document tables (spec 018).

Revision ID: 0015_data_tables
Revises: 0014_evaluation_feedback
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR

from alembic import op

revision: str = "0015_data_tables"
down_revision: str | None = "0014_evaluation_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "data_tables",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("department_ids", ARRAY(sa.Uuid()), nullable=False),
        sa.Column("classification", sa.String(16), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("caption", sa.Text(), nullable=False),
        sa.Column("section", JSONB(), nullable=False),
        sa.Column("page", sa.Integer()),
        sa.Column("columns", JSONB(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("search", TSVECTOR(), nullable=False),
    )
    op.create_index("ix_data_tables_tenant_document", "data_tables", ["tenant_id", "document_id"])
    op.create_index("ix_data_tables_search", "data_tables", ["search"], postgresql_using="gin")
    op.create_table(
        "data_table_rows",
        sa.Column(
            "table_id",
            sa.Uuid(),
            sa.ForeignKey("data_tables.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("row_no", sa.Integer(), primary_key=True),
        sa.Column("is_total", sa.Boolean(), nullable=False),
        sa.Column("cells", JSONB(), nullable=False),
    )
    op.create_table(
        "table_index_state",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        sa.Column("department_ids", ARRAY(sa.Uuid()), nullable=False),
        sa.Column("classification", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("table_count", sa.Integer(), nullable=False),
        sa.Column("skipped_count", sa.Integer(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('indexed', 'pending', 'failed')", name="ck_table_index_state_status"
        ),
    )


def downgrade() -> None:
    op.drop_table("table_index_state")
    op.drop_table("data_table_rows")
    op.drop_table("data_tables")
