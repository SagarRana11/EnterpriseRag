"""Table storage (spec 018). Internal to the tables module; no foreign keys into other modules'
tables (C-ARCH-1)."""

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
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.tables.schemas import TableStatus

_STATUSES = ", ".join(f"'{s.value}'" for s in TableStatus)


class DataTable(Base):
    __tablename__ = "data_tables"
    __table_args__ = (
        Index("ix_data_tables_tenant_document", "tenant_id", "document_id"),
        Index("ix_data_tables_search", "search", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Copies for the first filter only; ingestion decides at query time (BR-TSQ-01).
    department_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), nullable=False)
    classification: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    caption: Mapped[str] = mapped_column(Text, nullable=False)
    section: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    page: Mapped[int | None] = mapped_column(Integer)
    columns: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    search: Mapped[Any] = mapped_column(TSVECTOR, nullable=False)  # FR-TSQ-09


class DataTableRow(Base):
    __tablename__ = "data_table_rows"

    table_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("data_tables.id", ondelete="CASCADE"), primary_key=True
    )
    row_no: Mapped[int] = mapped_column(Integer, primary_key=True)
    is_total: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cells: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class TableIndexState(Base):
    __tablename__ = "table_index_state"
    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUSES})", name="ck_table_index_state_status"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extractor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    department_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), nullable=False)
    classification: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    table_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
