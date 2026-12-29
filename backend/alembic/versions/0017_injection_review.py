"""Review of the injection-risk flag (spec 021): incomplete checks and the "safe" mark.

Revision ID: 0017_injection_review
Revises: 0016_graphrag
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0017_injection_review"
down_revision: str | None = "0016_graphrag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # D-0185: versions flagged before this change keep the label Suspicious, so no backfill.
    op.add_column(
        "document_versions",
        sa.Column(
            "injection_incomplete", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column(
        "document_versions",
        sa.Column("injection_reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("document_versions", sa.Column("injection_reviewed_by", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("document_versions", "injection_reviewed_by")
    op.drop_column("document_versions", "injection_reviewed_at")
    op.drop_column("document_versions", "injection_incomplete")
