"""GraphRAG bookkeeping in Postgres (spec 019). The graph itself is in Neo4j and can be rebuilt
from `graph_extracts` without the LLM (ADR-0011). No foreign keys into other modules' tables."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.graphrag.schemas import GraphStatus

_STATUSES = ", ".join(f"'{s.value}'" for s in GraphStatus)


class GraphDepartment(Base):
    """A department without a row is off (FR-GRF-01)."""

    __tablename__ = "graph_departments"

    department_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Off and still holding nodes: the job that removes them has not finished.
    cleared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GraphExtract(Base):
    """FR-GRF-06: what one chunk text gave. `failed`: the LLM answer could not be used."""

    __tablename__ = "graph_extracts"

    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    text_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extractor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    failed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class GraphIndexState(Base):
    __tablename__ = "graph_index_state"
    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUSES})", name="ck_graph_index_state_status"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False, index=True)
    version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    extractor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # FR-GRF-08: the passages the graph was made from. Chunks made again for the same version
    # have other texts, and evidence is found by text.
    passages_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # When those chunks were indexed. The sweep compares it: the event of a re-index can be lost.
    chunks_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What Neo4j holds now, not what is wanted: a failed re-tag must stay visible to the sweep.
    department_ids: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid), nullable=False)
    classification: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    chunks_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunks_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Chunks above GRAPH_MAX_CHUNKS, never extracted.
    chunks_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
