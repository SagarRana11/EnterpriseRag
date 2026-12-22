"""Chunking tables (FR-CHK-07, plan "Database changes"). Internal to the chunking module.

No foreign keys into ingestion or auth tables: modules never reference each other's tables,
so the Phase 5 split stays mechanical (C-ARCH-1). Ids are copied from ingestion.service.
"""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.chunking.schemas import IndexStatus

_STATUSES = ", ".join(f"'{s.value}'" for s in IndexStatus)


class ChunkIndexState(Base):
    __tablename__ = "chunk_index_state"
    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUSES})", name="ck_chunk_index_state_status"),
        CheckConstraint("chunk_count >= 0", name="ck_chunk_index_state_chunk_count"),
        CheckConstraint("attempts >= 0", name="ck_chunk_index_state_attempts"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default=IndexStatus.PENDING)
    indexed_version_id: Mapped[uuid.UUID | None] = mapped_column()
    indexed_version: Mapped[int | None] = mapped_column(Integer)
    target_version_id: Mapped[uuid.UUID | None] = mapped_column()
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunker_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)  # FR-CK2-10
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
