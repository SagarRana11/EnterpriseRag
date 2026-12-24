"""Public types of the chunking module (NFR-CHK-05, FR-CHK-07)."""

import enum
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class IndexStatus(enum.StrEnum):
    # FR-CHK-07
    PENDING = "pending"
    INDEXING = "indexing"
    INDEXED = "indexed"
    FAILED = "failed"


class IndexState(BaseModel):
    """Index state of one document. `error` is a safe message only (NFR-CHK-04)."""

    model_config = ConfigDict(from_attributes=True, frozen=True)

    tenant_id: uuid.UUID
    document_id: uuid.UUID
    status: IndexStatus
    indexed_version_id: uuid.UUID | None
    indexed_version: int | None
    target_version_id: uuid.UUID | None
    chunk_count: int
    error: str | None
    attempts: int
    updated_at: datetime


class ChunkPayload(BaseModel):
    """Payload of one Qdrant point (FR-CHK-04); retrieval reads it (FR-CHK-12)."""

    model_config = ConfigDict(frozen=True)

    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    chunk_index: int
    text: str
    # FR-CK2-07: context blurb used for vectors only; points before spec 016 carry none.
    context: str = ""
    # FR-TSQ-13: the larger chunk this one was cut from; `parent_text` is None when they are equal.
    parent_index: int | None = None
    parent_text: str | None = None
    section: list[str]
    page_start: int | None
    page_end: int | None
    kind: Literal["text", "table"]
    source: Literal["upload", "gdrive"]
    title: str
    filename: str
    # FR-ACC-09. Points written before spec 013 carry none and read as `internal`.
    classification: Literal["public", "internal", "confidential"] = "internal"


class ChunkView(BaseModel):
    """One indexed chunk as the Admin chunk list shows it (FR-CHK-16)."""

    chunk_index: int
    parent_index: int | None = None  # FR-TSQ-13
    text: str
    section: list[str]
    page_start: int | None
    page_end: int | None
    kind: Literal["text", "table"]


class ChunkList(BaseModel):
    """FR-CHK-16: the indexed version's chunks; empty until a version is indexed."""

    index_status: IndexStatus | None
    version_id: uuid.UUID | None
    version: int | None
    chunks: list[ChunkView]


class PassageText(BaseModel):
    """One passage as the answer would show it: a chunk, or the parent of child chunks."""

    index: int
    text: str
    section: list[str]
    page_start: int | None
    page_end: int | None


class DocumentPassages(BaseModel):
    version_id: uuid.UUID
    version: int
    title: str
    filename: str
    indexed_at: datetime
    passages: list[PassageText]
