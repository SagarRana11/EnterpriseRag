"""Public request/response contracts of the ingestion module (C-ARCH-2)."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.modules.access.schemas import Classification

SourceName = Literal["upload", "gdrive"]
StatusName = Literal[
    "pending", "processing", "ready", "failed", "quarantined", "awaiting_review", "rejected"
]


CheckName = Literal["malware", "parsing", "prompt_injection", "pii", "picture_description"]
CheckState = Literal[
    "pending", "running", "passed", "issue_found", "incomplete", "not_run", "failed"
]


class CheckResult(BaseModel):
    """One ingestion check's outcome (FR-ING-17). `detail` names rules or entity types
    only, never content or PII values (NFR-ING-04)."""

    name: CheckName
    result: CheckState
    detail: str | None = None


class ReviewBrief(BaseModel):
    """FR-PII-12: where the review of a version stands (spec 023)."""

    review_id: uuid.UUID
    state: str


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
    # FR-INJ-12: contextual injection risk (spec 015); null before the scan.
    injection_risk: Literal["benign", "suspicious", "malicious"] | None = None
    injection_reason: str | None = None
    injection_incomplete: bool = False  # FR-RRV-05
    injection_reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    checks: list[CheckResult]
    review: ReviewBrief | None = None


class DocumentOut(BaseModel):
    id: uuid.UUID
    title: str
    source: SourceName
    department_ids: list[uuid.UUID]
    classification: Classification
    category_id: uuid.UUID | None = None  # FR-PII-22; null is the category General
    active_version_id: uuid.UUID | None
    latest_version: VersionOut | None
    created_by: uuid.UUID
    created_at: datetime
    updated_at: datetime
    # FR-CHK-09, FR-CHK-18: null until the chunking module has a state for the document.
    index_status: Literal["pending", "indexing", "indexed", "failed"] | None = None
    indexed_version: int | None = None
    chunk_count: int | None = None


class IndexSummary(BaseModel):
    """Index state shown on documents (FR-CHK-09, FR-CHK-18), provided by the chunking module."""

    index_status: Literal["pending", "indexing", "indexed", "failed"]
    indexed_version: int | None
    chunk_count: int


class DocumentDetail(DocumentOut):
    versions: list[VersionOut]


class UploadAccepted(BaseModel):
    """FR-ING-03: 202 for a new version; BR-ING-02: `created=False` with 200 for a duplicate."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    status: StatusName
    created: bool


class QuarantineDecision(BaseModel):
    """FR-ING-10: Admin decision on a quarantined version."""

    decision: Literal["approve", "reject"]


class ParsedElement(BaseModel):
    """One reading-order element of parsed.json (FR-ING-09). `section` is the heading path,
    outermost first; for headings it ends with the heading itself. `page` is 1-based, None
    for formats without pages."""

    kind: Literal["heading", "text", "table", "figure"]
    text: str
    page: int | None
    section: list[str]
    # FR-FIG-01: picture PNG between parse and description; never written to parsed.json.
    image_png: bytes | None = Field(default=None, exclude=True, repr=False)
    # FR-FIG-09, FR-FIG-10: figure title and surrounding text for the describe step only.
    caption: str | None = Field(default=None, exclude=True)
    context: str | None = Field(default=None, exclude=True, repr=False)
    # FR-FIG-19: chart figures get no Mermaid; the describe step strips it.
    chart: bool = Field(default=False, exclude=True)
    # FR-FIG-25: set on a figure that is a formula, to the text recognition read there (may be
    # empty). The describe step reads the formula and makes it a `text` element.
    formula: str | None = Field(default=None, exclude=True, repr=False)


class ParsedDocument(BaseModel):
    """parsed.json contract read by chunking (FR-ING-16)."""

    schema_version: Literal[1] = 1
    page_count: int
    elements: list[ParsedElement]

    @property
    def text(self) -> str:
        return "\n\n".join(e.text for e in self.elements)


class ReadyVersionRef(BaseModel):
    """Active version of a live document (FR-ING-16). (`changed_at`, `document_id`) of the
    last row read is the cursor for the next `list_ready_versions` call."""

    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    changed_at: datetime
    # Where the document belongs now, so a sweep can spot a missed re-tag (specs 018, 019).
    department_ids: list[uuid.UUID] = Field(default_factory=list)
    classification: Classification = Classification.INTERNAL


class DocumentAccess(BaseModel):
    """FR-ACC-07: where a live document belongs and how it is classified."""

    department_ids: list[uuid.UUID]
    classification: Classification
    category_id: uuid.UUID | None = None  # FR-PII-22: for documents this access creates


class DocumentAccessIn(BaseModel):
    """Body of `PATCH /documents/{id}/access` (FR-ACC-15)."""

    department_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    classification: Classification


class ActiveParsed(BaseModel):
    """Parsed output of a document's active version, for chunking (FR-ING-16)."""

    # FR-ACC-09: chunking writes the chunks to these departments' collections.
    department_ids: list[uuid.UUID] = Field(default_factory=list)
    classification: Classification = Classification.INTERNAL

    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    title: str
    filename: str
    mime_type: str
    source: Literal["upload", "gdrive"]
    parsed: ParsedDocument


class ReviewVersion(BaseModel):
    """A version as the review step sees it. Title and file name are not masked yet."""

    tenant_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    title: str
    filename: str
    department_ids: list[uuid.UUID]
    classification: str
    category_id: uuid.UUID | None
    uploaded_by: uuid.UUID
    status: StatusName


class ActiveVersion(ReviewVersion):
    reviewed: bool


class ReleasedText(BaseModel):
    """The approved result (BR-PII-03)."""

    title: str
    filename: str
    parsed: ParsedDocument
    entities: list[str]


class GdriveAuthUrl(BaseModel):
    url: str


class GdriveConnectionOut(BaseModel):
    account_email: str
    status: Literal["active", "revoked"]
    created_by: uuid.UUID
    created_at: datetime


class GdriveFolderIn(BaseModel):
    folder_id: str
    department_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    classification: Classification = Classification.INTERNAL
    category_id: uuid.UUID | None = None


class GdriveFolderOut(BaseModel):
    id: uuid.UUID
    folder_id: str
    name: str
    department_ids: list[uuid.UUID]
    classification: Classification
    category_id: uuid.UUID | None = None
    last_synced_at: datetime | None


class DriveItemOut(BaseModel):
    """One entry of a Drive folder listing for the picker."""

    id: str
    name: str
    mime_type: str
    is_folder: bool
    supported: bool  # an importable document type (folders: False)
    size: int | None
    modified_time: str


class GdriveImportIn(BaseModel):
    # Same allowlist as gdrive.valid_drive_id, so a bad id is a 422, not a 404 (D-0060).
    file_ids: list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,200}$")]] = Field(
        min_length=1, max_length=50
    )
    department_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    classification: Classification = Classification.INTERNAL
    category_id: uuid.UUID | None = None


class GdriveImportOut(BaseModel):
    """FR-ING-19: how far one picked Drive file got. `reason` is a safe message (NFR-ING-04)."""

    file_id: str
    name: str | None = None  # unknown until the worker has read the file's metadata
    state: Literal["queued", "downloading", "imported", "unchanged", "skipped", "failed"]
    reason: str | None = None
    document_id: uuid.UUID | None = None
    updated_at: datetime


class SyncAccepted(BaseModel):
    queued: bool


class SyncResult(BaseModel):
    """FR-ING-14 counts of one tenant sync (D-0056: skipped = unsupported or too large)."""

    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
