"""Ingestion tables (spec 003, FR-ING-01, plan "Database changes"). New tables only.

Revision ID: 0003_ingestion
Revises: 0002_auth
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0003_ingestion"
down_revision: str | None = "0002_auth"
branch_labels: str | None = None
depends_on: str | None = None


def _ts(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    source = sa.Enum("upload", "gdrive", name="document_source")
    status = sa.Enum(
        "pending",
        "processing",
        "ready",
        "failed",
        "quarantined",
        "rejected",
        name="document_version_status",
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("source", source, nullable=False),
        sa.Column("source_ref", sa.String(200)),
        sa.Column("active_version_id", sa.Uuid()),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_documents_tenant_id", "documents", ["tenant_id"])
    op.create_index(
        "uq_documents_tenant_source_ref",
        "documents",
        ["tenant_id", "source_ref"],
        unique=True,
        postgresql_where=sa.text("source = 'gdrive'"),
    )
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("documents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("object_key", sa.String(1024), nullable=False),
        sa.Column("filename", sa.String(500), nullable=False),
        sa.Column("mime_type", sa.String(200), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("status", status, server_default="pending", nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("pii_entities", JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("quarantine_reason", sa.Text()),
        _ts("created_at"),
        _ts("updated_at"),
        sa.UniqueConstraint("document_id", "version", name="uq_document_versions_document_version"),
        sa.CheckConstraint("version >= 1", name="ck_document_versions_version_positive"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_document_versions_size_nonnegative"),
        sa.CheckConstraint("attempts >= 0", name="ck_document_versions_attempts_nonnegative"),
    )
    op.create_index("ix_document_versions_document_id", "document_versions", ["document_id"])
    op.create_index(
        "ix_document_versions_tenant_sha256", "document_versions", ["tenant_id", "sha256"]
    )
    op.create_foreign_key(
        "fk_documents_active_version_id",
        "documents",
        "document_versions",
        ["active_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "gdrive_connections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("encrypted_refresh_token", sa.LargeBinary(), nullable=False),
        sa.Column("account_email", sa.String(320), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        _ts("created_at"),
        _ts("updated_at"),
    )
    op.create_table(
        "gdrive_folders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "connection_id",
            sa.Uuid(),
            sa.ForeignKey("gdrive_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("folder_id", sa.String(200), nullable=False),
        sa.Column("name", sa.String(500), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("tenant_id", "folder_id", name="uq_gdrive_folders_tenant_folder"),
    )
    op.create_index("ix_gdrive_folders_connection_id", "gdrive_folders", ["connection_id"])


def downgrade() -> None:
    op.drop_table("gdrive_folders")
    op.drop_table("gdrive_connections")
    op.drop_constraint("fk_documents_active_version_id", "documents", type_="foreignkey")
    op.drop_table("document_versions")
    op.drop_table("documents")
    bind = op.get_bind()
    sa.Enum(name="document_version_status").drop(bind, checkfirst=True)
    sa.Enum(name="document_source").drop(bind, checkfirst=True)
