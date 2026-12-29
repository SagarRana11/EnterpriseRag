"""Chunker version on chunk index state (spec 016, FR-CK2-10).

Revision ID: 0012_chunker_version
Revises: 0011_injection_risk
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0012_chunker_version"
down_revision: str | None = "0011_injection_risk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "chunk_index_state",
        sa.Column("chunker_version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("chunk_index_state", "chunker_version")
