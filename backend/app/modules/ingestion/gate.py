"""What ingestion needs from the review step (spec 023, MD-4)."""

import uuid
from collections.abc import Sequence
from typing import Protocol

from app.modules.ingestion.models import Document, DocumentVersion, VersionStatus
from app.modules.ingestion.schemas import ParsedDocument, ReviewBrief, ReviewVersion


class UnknownCategory(ValueError):
    pass


class ReviewGate(Protocol):
    """Port implemented by the privacy module. `enabled` is PII_REVIEW_ENABLED; the other calls
    also work while it is off, for versions that still wait."""

    @property
    def enabled(self) -> bool: ...
    async def open(self, version: ReviewVersion, parsed: ParsedDocument) -> None:
        """Saves the review copy and evaluates it. Safe to call again."""

    async def hold(self, version: ReviewVersion, parsed: ParsedDocument) -> None:
        """FR-PII-12: keeps the text of a quarantined version; nothing else runs on it."""

    async def resume(self, version: ReviewVersion) -> None:
        """A manager released it from quarantine."""

    async def drop(self, versions: Sequence[ReviewVersion]) -> None:
        """Rejected or deleted: closes the review and deletes the copy."""

    async def briefs(
        self, tenant_id: uuid.UUID, version_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, ReviewBrief]: ...
    async def check_category(
        self, tenant_id: uuid.UUID, category_id: uuid.UUID | None
    ) -> uuid.UUID | None:
        """The category a new document may have; raises `UnknownCategory`."""


def review_version(d: Document, v: DocumentVersion) -> ReviewVersion:
    return ReviewVersion(
        tenant_id=v.tenant_id,
        document_id=v.document_id,
        version_id=v.id,
        version=v.version,
        title=d.title,
        filename=v.filename,
        department_ids=list(d.department_ids),
        classification=d.classification,
        category_id=d.category_id,
        uploaded_by=v.uploaded_by or d.created_by,
        status=VersionStatus(v.status).value,
    )
