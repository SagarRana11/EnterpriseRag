"""Public request/response contracts of the ingestion module (C-ARCH-2)."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

SourceName = Literal["upload", "gdrive"]
StatusName = Literal["pending", "processing", "ready", "failed", "quarantined", "rejected"]


class VersionOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    version: int
    filename: str
    mime_type: str
    size_bytes: int
    sha256: str
    status: StatusName
    # Safe message only (FR-ING-12); never document content.
    error: str | None
    attempts: int
    pii_entities: list[str]
    quarantine_reason: str | None
    created_at: datetime
    updated_at: datetime


class DocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    source: SourceName
    active_version_id: uuid.UUID | None
    latest_version: VersionOut | None
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime


class DocumentDetail(DocumentOut):
    versions: list[VersionOut]


class UploadAccepted(BaseModel):
    """FR-ING-03: 202 for a new version; BR-ING-02: `created=False` with 200 for a duplicate."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    status: StatusName
    created: bool
