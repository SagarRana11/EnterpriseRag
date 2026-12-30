"""PII policies and review (spec 023): policies, categories, reviews, requests, audit log, and
what ingestion keeps about a version that waits for review.

Revision ID: 0019_pii_policies
Revises: 0018_ingestion_step
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0019_pii_policies"
down_revision: str | None = "0018_ingestion_step"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = postgresql.JSONB
TS = sa.DateTime(timezone=True)


def _now(name: str = "created_at") -> sa.Column[object]:
    return sa.Column(name, TS, server_default=sa.func.now(), nullable=False)


def _flag(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Boolean(), server_default=sa.text("false"), nullable=False)


def _count(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Integer(), server_default=sa.text("0"), nullable=False)


def upgrade() -> None:
    op.execute("ALTER TYPE document_version_status ADD VALUE IF NOT EXISTS 'awaiting_review'")
    op.add_column("document_versions", sa.Column("uploaded_by", sa.Uuid(), nullable=True))
    op.add_column("document_versions", _flag("needs_review"))
    op.add_column("document_versions", _flag("reviewed"))
    op.execute(
        "UPDATE document_versions v SET uploaded_by = d.created_by FROM documents d "
        "WHERE d.id = v.document_id"
    )
    # Null means the category General, so existing rows need no value.
    op.add_column("documents", sa.Column("category_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("alias_code", sa.String(16), nullable=True))
    op.create_index(
        "uq_documents_tenant_alias_code", "documents", ["tenant_id", "alias_code"], unique=True
    )
    op.add_column("gdrive_folders", sa.Column("category_id", sa.Uuid(), nullable=True))

    op.create_table(
        "pii_categories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _flag("general"),
        _now(),
    )
    op.create_index(
        "uq_pii_categories_tenant_name",
        "pii_categories",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "pii_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("rules", JSON(), nullable=False),
        sa.Column("locks", JSON(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        _now(),
        sa.CheckConstraint("version >= 1", name="ck_pii_policies_version"),
        sa.CheckConstraint(
            "(level = 'platform' AND tenant_id IS NULL AND category_id IS NULL)"
            " OR (level = 'organisation' AND tenant_id IS NOT NULL AND category_id IS NULL)"
            " OR (level = 'category' AND tenant_id IS NOT NULL AND category_id IS NOT NULL)",
            name="ck_pii_policies_level",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "level",
            "category_id",
            "version",
            name="uq_pii_policies_version",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_table(
        "pii_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        _count("revision"),
        _count("evaluation"),
        _count("attempts"),
        sa.Column("alias_code", sa.String(16), nullable=True),
        sa.Column("policies", JSON(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("entities", JSON(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("corrections", JSON(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        _flag("settled"),
        _count("detections"),
        _count("uncertain"),
        sa.Column("error", sa.String(200), nullable=True),
        _flag("cleared"),
        sa.Column("waiting_since", TS, nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("closed_at", TS, nullable=True),
        _now(),
        _now("updated_at"),
        sa.CheckConstraint(
            "state IN ('evaluating', 'admin_decision', 'uploader_review', 'releasing',"
            " 'released', 'rejected')",
            name="ck_pii_reviews_state",
        ),
    )
    op.create_index("ix_pii_reviews_tenant_state", "pii_reviews", ["tenant_id", "state"])
    op.create_index("ix_pii_reviews_document", "pii_reviews", ["document_id"])
    op.create_table(
        "pii_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "review_id",
            sa.Uuid(),
            sa.ForeignKey("pii_reviews.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("entity", sa.String(64), nullable=False),
        sa.Column("label", sa.String(20), nullable=False),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        _flag("uncertain"),
        _flag("wrong"),
        _flag("marked"),
        sa.Column("count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "pii_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "review_id",
            sa.Uuid(),
            sa.ForeignKey("pii_reviews.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("entity", sa.String(64), nullable=True),
        sa.Column("label", sa.String(20), nullable=True),
        sa.Column("action", sa.String(10), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        _now("requested_at"),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", TS, nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        _flag("self_decided"),
    )
    op.create_table(
        "pii_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("at", TS, server_default=sa.func.now(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("review_id", sa.Uuid(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("refs", JSON(), server_default=sa.text("'{}'::jsonb"), nullable=False),
    )
    op.create_index("ix_pii_audit_tenant_at", "pii_audit", ["tenant_id", "at", "id"])


def downgrade() -> None:
    waiting = op.get_bind().scalar(
        sa.text(
            "SELECT count(*) FROM document_versions WHERE status::text = 'awaiting_review'"
            " OR (needs_review AND NOT reviewed AND status::text = 'quarantined')"
        )
    )
    if waiting:
        # The older code cannot read this status, and their text was never masked.
        raise RuntimeError(f"{waiting} document versions wait for review; decide them first")
    for table in (
        "pii_audit",
        "pii_requests",
        "pii_groups",
        "pii_reviews",
        "pii_policies",
        "pii_categories",
    ):
        op.drop_table(table)
    op.drop_column("gdrive_folders", "category_id")
    op.drop_index("uq_documents_tenant_alias_code", table_name="documents")
    op.drop_column("documents", "alias_code")
    op.drop_column("documents", "category_id")
    op.drop_column("document_versions", "reviewed")
    op.drop_column("document_versions", "needs_review")
    op.drop_column("document_versions", "uploaded_by")
    # Postgres cannot remove an enum value; `awaiting_review` stays unused.
