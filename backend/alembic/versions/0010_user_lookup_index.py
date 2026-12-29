"""Prefix index for the membership user lookup (spec 014, NFR-ULK-02).

Revision ID: 0010_user_lookup_index
Revises: 0009_department_access
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0010_user_lookup_index"
down_revision: str | None = "0009_department_access"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # `lower(email) LIKE 'x%'` can use only a pattern-ops index (the unique index is not one).
    op.execute(
        "CREATE INDEX ix_users_tenant_email_prefix "
        "ON users (tenant_id, lower(email) text_pattern_ops)"
    )


def downgrade() -> None:
    op.drop_index("ix_users_tenant_email_prefix", table_name="users")
