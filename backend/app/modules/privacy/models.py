"""Privacy tables (spec 023). Types, counts, positions and user ids; never a value (NFR-PII-04).
No foreign keys into other modules' tables (C-ARCH-1)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _time() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _flag(default: bool = False) -> Mapped[bool]:
    return mapped_column(
        Boolean, nullable=False, default=default, server_default=text(str(default).lower())
    )


def _count() -> Mapped[int]:
    return mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


class Category(Base):
    __tablename__ = "pii_categories"
    __table_args__ = (
        Index("uq_pii_categories_tenant_name", "tenant_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    enabled: Mapped[bool] = _flag(True)
    general: Mapped[bool] = _flag()
    created_at: Mapped[datetime] = _time()


class Policy(Base):
    """FR-PII-04: rows are only added. The platform's rows have no tenant."""

    __tablename__ = "pii_policies"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_pii_policies_version"),
        CheckConstraint(
            "(level = 'platform' AND tenant_id IS NULL AND category_id IS NULL)"
            " OR (level = 'organisation' AND tenant_id IS NOT NULL AND category_id IS NULL)"
            " OR (level = 'category' AND tenant_id IS NOT NULL AND category_id IS NOT NULL)",
            name="ck_pii_policies_level",
        ),
        UniqueConstraint(
            "tenant_id",
            "level",
            "category_id",
            "version",
            name="uq_pii_policies_version",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID | None] = mapped_column()
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    category_id: Mapped[uuid.UUID | None] = mapped_column()
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    rules: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    locks: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = _time()


class Review(Base):
    __tablename__ = "pii_reviews"
    __table_args__ = (
        CheckConstraint(
            "state IN ('evaluating', 'admin_decision', 'uploader_review', 'releasing',"
            " 'released', 'rejected')",
            name="ck_pii_reviews_state",
        ),
        Index("ix_pii_reviews_tenant_state", "tenant_id", "state"),
        Index("ix_pii_reviews_document", "document_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False, unique=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    category_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    # FR-PII-18: every change of the result gives the next number; approval names one.
    revision: Mapped[int] = _count()
    # Counts how often the review copy was written, so a cached one is never used after that.
    evaluation: Mapped[int] = _count()
    attempts: Mapped[int] = _count()
    alias_code: Mapped[str | None] = mapped_column(String(16))
    # Level -> policy version the result was made with (AC-PII-02).
    policies: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False, default=dict)
    entities: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    corrections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    settled: Mapped[bool] = _flag()
    detections: Mapped[int] = _count()
    uncertain: Mapped[int] = _count()
    error: Mapped[str | None] = mapped_column(String(200))
    cleared: Mapped[bool] = _flag()  # rejected, and its review copy is gone
    waiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column()
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _time()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ReviewCount(Base):
    """How many detections of one type, label and action the current revision has."""

    __tablename__ = "pii_groups"

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    review_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pii_reviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    entity: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(20), nullable=False)
    action: Mapped[str] = mapped_column(String(10), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    uncertain: Mapped[bool] = _flag()
    wrong: Mapped[bool] = _flag()
    marked: Mapped[bool] = _flag()
    count: Mapped[int] = mapped_column(Integer, nullable=False)


class ReviewRequest(Base):
    __tablename__ = "pii_requests"

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    review_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pii_reviews.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    entity: Mapped[str | None] = mapped_column(String(64))
    label: Mapped[str | None] = mapped_column(String(20))
    action: Mapped[str | None] = mapped_column(String(10))
    reason: Mapped[str | None] = mapped_column(Text)  # masked before it is stored
    requested_by: Mapped[uuid.UUID | None] = mapped_column()
    requested_at: Mapped[datetime] = _time()
    decided_by: Mapped[uuid.UUID | None] = mapped_column()
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_reason: Mapped[str | None] = mapped_column(Text)
    self_decided: Mapped[bool] = _flag()


class AuditRow(Base):
    """FR-PII-25: rows are only added."""

    __tablename__ = "pii_audit"
    __table_args__ = (Index("ix_pii_audit_tenant_at", "tenant_id", "at", "id"),)

    id: Mapped[uuid.UUID] = _id()
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    at: Mapped[datetime] = _time()
    user_id: Mapped[uuid.UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    review_id: Mapped[uuid.UUID | None] = mapped_column()
    document_id: Mapped[uuid.UUID | None] = mapped_column()
    refs: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
