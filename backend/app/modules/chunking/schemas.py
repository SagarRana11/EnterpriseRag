"""Public types of the chunking module (NFR-CHK-05, FR-CHK-07)."""

import enum
import uuid
from datetime import datetime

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
