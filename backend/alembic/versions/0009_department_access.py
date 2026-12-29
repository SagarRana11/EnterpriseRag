"""Departments, memberships, document departments and classification (spec 013).

Existing documents and Drive folders move to each tenant's Unassigned department as `internal`
(FR-ACC-17). Additive only; downgrade drops the new tables and columns.

Revision ID: 0009_department_access
Revises: 0008_security_events
"""

import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_department_access"
down_revision: str | None = "0008_security_events"
branch_labels: str | None = None
depends_on: str | None = None


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "departments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("purge_token_hash", sa.String(64)),
        sa.Column("purge_token_expires_at", sa.DateTime(timezone=True)),
        _created(),
        sa.UniqueConstraint("tenant_id", "slug", name="uq_departments_tenant_slug"),
    )
    op.create_index("ix_departments_tenant_id", "departments", ["tenant_id"])
    op.create_table(
        "memberships",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "department_id",
            sa.Uuid(),
            sa.ForeignKey("departments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        _created(),
        sa.UniqueConstraint("user_id", "department_id", name="uq_memberships_user_department"),
    )
    op.create_index("ix_memberships_tenant_user", "memberships", ["tenant_id", "user_id"])
    op.create_index("ix_memberships_department_id", "memberships", ["department_id"])
    for table in ("documents", "gdrive_folders"):
        op.add_column(
            table,
            sa.Column(
                "department_ids",
                postgresql.ARRAY(sa.Uuid()),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
        )
        op.add_column(
            table,
            sa.Column("classification", sa.String(16), nullable=False, server_default="internal"),
        )
    # Same ids as access.schemas.unassigned_id: uuid5(tenant_id, "unassigned").
    bind = op.get_bind()
    tenants = [row[0] for row in bind.execute(sa.text("SELECT id FROM tenants"))]
    for tenant_id in tenants:
        unassigned = uuid.uuid5(tenant_id, "unassigned")
        for table in ("documents", "gdrive_folders"):
            bind.execute(
                sa.text(
                    f"UPDATE {table} SET department_ids = ARRAY[CAST(:d AS uuid)] "  # noqa: S608
                    "WHERE tenant_id = :t"
                ),
                {"d": str(unassigned), "t": tenant_id},
            )


def downgrade() -> None:
    for table in ("gdrive_folders", "documents"):
        op.drop_column(table, "classification")
        op.drop_column(table, "department_ids")
    op.drop_index("ix_memberships_department_id", table_name="memberships")
    op.drop_index("ix_memberships_tenant_user", table_name="memberships")
    op.drop_table("memberships")
    op.drop_index("ix_departments_tenant_id", table_name="departments")
    op.drop_table("departments")
