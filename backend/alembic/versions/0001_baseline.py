"""Empty baseline; module tables arrive in later specs (spec 001 plan).

Revision ID: 0001_baseline
Revises:
"""

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
