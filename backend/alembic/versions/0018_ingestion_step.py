"""Which ingestion step is running now, so the upload checks can advance one by one (FR-ING-20).

Revision ID: 0018_ingestion_step
Revises: 0017_injection_review
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0018_ingestion_step"
down_revision: str | None = "0017_injection_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Null means no step is running, which is right for every existing row.
    op.add_column("document_versions", sa.Column("current_step", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("document_versions", "current_step")
