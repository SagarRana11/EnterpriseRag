"""Picture description counts on document versions (spec 006, FR-FIG-07).

Two nullable columns; downgrade drops them.

Revision ID: 0006_figure_counts
Revises: 0005_chunk_index
"""

import sqlalchemy as sa

from alembic import op

revision: str = "0006_figure_counts"
down_revision: str | None = "0005_chunk_index"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.add_column("document_versions", sa.Column("figures_total", sa.Integer()))
    op.add_column("document_versions", sa.Column("figures_described", sa.Integer()))


def downgrade() -> None:
    op.drop_column("document_versions", "figures_described")
    op.drop_column("document_versions", "figures_total")
