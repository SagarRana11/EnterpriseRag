"""Drive sync columns (D-0056): connection status, version source revision.

Additive only: two nullable/defaulted columns; downgrade drops them.

Revision ID: 0004_gdrive_sync
Revises: 0003_ingestion
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0004_gdrive_sync"
down_revision: str | None = "0003_ingestion"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column(
        "gdrive_connections",
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
    )
    op.add_column("document_versions", sa.Column("source_revision", sa.String(200)))


def downgrade() -> None:
    op.drop_column("document_versions", "source_revision")
    op.drop_column("gdrive_connections", "status")
