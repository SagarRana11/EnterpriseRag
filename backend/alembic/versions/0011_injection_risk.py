"""Contextual injection risk on document versions (spec 015, FR-INJ-09).

Revision ID: 0011_injection_risk
Revises: 0010_user_lookup_index
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0011_injection_risk"
down_revision: str | None = "0010_user_lookup_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("document_versions", sa.Column("injection_risk", sa.String(16), nullable=True))
    op.add_column("document_versions", sa.Column("injection_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("document_versions", "injection_reason")
    op.drop_column("document_versions", "injection_risk")
