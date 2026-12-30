"""Ingestion tables (FR-ING-01, plan "Database changes"). Internal to the ingestion module.

`tenant_id` and `created_by` carry no foreign keys to auth tables: modules never reference
each other's tables, so the Phase 5 split stays mechanical (C-ARCH-1).
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Source(enum.StrEnum):
    UPLOAD = "upload"
    GDRIVE = "gdrive"


class VersionStatus(enum.StrEnum):
    # FR-ING-06: pending -> processing -> ready | failed | quarantined | rejected.
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    # FR-PII-12: parsed, and waiting for a person to approve what is masked.
    AWAITING_REVIEW = "awaiting_review"
    REJECTED = "rejected"


def _values(e: type[enum.StrEnum]) -> list[str]:
    return [m.value for m in e]


def _created() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _updated() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        Index("uq_documents_tenant_alias_code", "tenant_id", "alias_code", unique=True),
        # One platform document per Drive file (plan "Database changes").
        Index(
            "uq_documents_tenant_source_ref",
            "tenant_id",
            "source_ref",
            unique=True,
            postgresql_where=text("source = 'gdrive'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    source: Mapped[Source] = mapped_column(
        Enum(Source, name="document_source", values_callable=_values), nullable=False
    )
    # Drive file id; null for uploads.
    source_ref: Mapped[str | None] = mapped_column(String(200))
    # FR-ING-04: set only when a version reaches `ready`.
    active_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey(
            "document_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_documents_active_version_id",
        )
    )
    # FR-ACC-07: departments (access module ids, no foreign key: C-ARCH-1) and classification.
    department_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid), nullable=False, server_default=text("'{}'")
    )
    classification: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="internal"
    )
    # FR-PII-22: privacy module id, no foreign key (C-ARCH-1); null means General.
    category_id: Mapped[uuid.UUID | None] = mapped_column()
    # FR-PII-07: the document's part of an alias such as PERSON_1-A7F3.
    alias_code: Mapped[str | None] = mapped_column(String(16))
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        # BR-ING-02: versions are never overwritten.
        UniqueConstraint("document_id", "version", name="uq_document_versions_document_version"),
        Index("ix_document_versions_tenant_sha256", "tenant_id", "sha256"),
        CheckConstraint("version >= 1", name="ck_document_versions_version_positive"),
        CheckConstraint("size_bytes >= 0", name="ck_document_versions_size_nonnegative"),
        CheckConstraint("attempts >= 0", name="ck_document_versions_attempts_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    object_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(200), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[VersionStatus] = mapped_column(
        Enum(VersionStatus, name="document_version_status", values_callable=_values),
        nullable=False,
        server_default=VersionStatus.PENDING.value,
    )
    # FR-ING-20: name of the check running now; null when the pipeline is not running.
    current_step: Mapped[str | None] = mapped_column(String(32))
    # Safe message only (FR-ING-12, NFR-ING-04): never document content.
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    # D-0056: Drive md5Checksum (or modifiedTime for Google-native files) this version was
    # downloaded at; a sync with the same marker skips the file. Null for uploads.
    source_revision: Mapped[str | None] = mapped_column(String(200))
    # FR-ING-11: entity types only, never PII values (NFR-ING-04).
    pii_entities: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    quarantine_reason: Mapped[str | None] = mapped_column(Text)
    # FR-INJ-09: benign | suspicious | malicious; null before the scan or for older rows.
    injection_risk: Mapped[str | None] = mapped_column(String(16))
    injection_reason: Mapped[str | None] = mapped_column(Text)
    # FR-RRV-05: suspicious only because sections were left unchecked.
    injection_incomplete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # FR-RRV-01: a manager marked the suspicious version safe; the finding above stays.
    injection_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    injection_reviewed_by: Mapped[uuid.UUID | None] = mapped_column()
    # Who reviews it (FR-PII-15); a later version can come from someone else than the document.
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column()
    # Went through the review step (FR-PII-31), and was released by it (FR-PII-19).
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    reviewed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # FR-FIG-07: pictures found and described at parse; null before parse or for older rows.
    figures_total: Mapped[int | None] = mapped_column(Integer)
    figures_described: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class ConnectionStatus(enum.StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"


class GdriveConnection(Base):
    __tablename__ = "gdrive_connections"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # One Drive connection per tenant (`DELETE /connectors/gdrive` has no id).
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, unique=True)
    # Fernet ciphertext of the OAuth refresh token (FR-ING-13); plaintext never stored.
    encrypted_refresh_token: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    account_email: Mapped[str] = mapped_column(String(320), nullable=False)
    # D-0056: `revoked` after Google refuses the refresh token; polling stops until reconnect.
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=ConnectionStatus.ACTIVE.value
    )
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = _created()
    updated_at: Mapped[datetime] = _updated()


class GdriveFolder(Base):
    __tablename__ = "gdrive_folders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "folder_id", name="uq_gdrive_folders_tenant_folder"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("gdrive_connections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    folder_id: Mapped[str] = mapped_column(String(200), nullable=False)
    name: Mapped[str] = mapped_column(String(500), nullable=False)
    # FR-ACC-08: files synced from this folder start with these (Q29, D-0126).
    department_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid), nullable=False, server_default=text("'{}'")
    )
    classification: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="internal"
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column()  # FR-PII-22
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
