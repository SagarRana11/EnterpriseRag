"""In-memory fakes for ingestion unit tests (plan: one fake per adapter)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import BinaryIO

from app.modules.ingestion.models import Document, DocumentVersion, VersionStatus
from app.modules.ingestion.redaction import Redacted
from app.modules.ingestion.scanners import ScannerUnavailableError, ScanResult
from app.modules.ingestion.schemas import ParsedDocument, ParsedElement
from app.modules.ingestion.storage import CHUNK, ObjectNotFoundError


class FakeObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}

    async def put_stream(self, key: str, stream: BinaryIO, content_type: str) -> None:
        self.objects[key] = (stream.read(), content_type)

    async def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = (data, content_type)

    async def get_bytes(self, key: str) -> bytes:
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        return self.objects[key][0]

    async def open_stream(self, key: str, chunk_size: int = CHUNK) -> AsyncIterator[bytes]:
        data = await self.get_bytes(key)

        async def chunks() -> AsyncIterator[bytes]:
            for i in range(0, len(data), chunk_size):
                yield data[i : i + chunk_size]

        return chunks()

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def exists(self, key: str) -> bool:
        return key in self.objects


class FakeIngestionRepo:
    """In-memory IngestionRepository; enforces tenant filtering and soft delete like SQL."""

    def __init__(self) -> None:
        self.documents: dict[uuid.UUID, Document] = {}
        self.versions_by_id: dict[uuid.UUID, DocumentVersion] = {}
        self.commits = 0
        self.rollbacks = 0

    def _stamp(self, row: Document | DocumentVersion) -> None:
        now = datetime.now(UTC)
        row.created_at = row.created_at or now
        row.updated_at = now

    async def add_document(self, document: Document) -> None:
        self._stamp(document)
        self.documents[document.id] = document

    async def add_version(self, version: DocumentVersion) -> None:
        if any(
            v.document_id == version.document_id and v.version == version.version
            for v in self.versions_by_id.values()
        ):
            raise ValueError("duplicate version")
        self._stamp(version)
        self.versions_by_id[version.id] = version

    async def document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> Document | None:
        d = self.documents.get(document_id)
        return d if d and d.tenant_id == tenant_id and d.deleted_at is None else None

    async def document_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> Document | None:
        return await self.document(tenant_id, document_id)

    async def list_documents(self, tenant_id: uuid.UUID) -> list[Document]:
        return [
            d for d in self.documents.values() if d.tenant_id == tenant_id and d.deleted_at is None
        ]

    async def versions(
        self, tenant_id: uuid.UUID, document_ids: Sequence[uuid.UUID]
    ) -> list[DocumentVersion]:
        return sorted(
            (
                v
                for v in self.versions_by_id.values()
                if v.tenant_id == tenant_id and v.document_id in document_ids
            ),
            key=lambda v: (str(v.document_id), v.version),
        )

    async def version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None:
        v = self.versions_by_id.get(version_id)
        if v is None or v.tenant_id != tenant_id or v.document_id != document_id:
            return None
        return v if await self.document(tenant_id, document_id) else None

    async def version_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID
    ) -> DocumentVersion | None:
        return await self.version(tenant_id, document_id, version_id)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class FakeEnqueuer:
    def __init__(self, fail: bool = False) -> None:
        self.jobs: list[uuid.UUID] = []
        self.fail = fail

    async def enqueue_ingest(self, version_id: uuid.UUID) -> None:
        if self.fail:
            raise ConnectionError("redis down")
        self.jobs.append(version_id)


class FakeScanner:
    """Flags content containing `marker`; `down=True` simulates clamd unavailable."""

    def __init__(self, marker: bytes = b"EICAR", down: bool = False) -> None:
        self.marker, self.down, self.scanned = marker, down, 0

    async def scan(self, chunks: AsyncIterator[bytes]) -> ScanResult:
        if self.down:
            raise ScannerUnavailableError("clamd unavailable: ConnectionRefusedError")
        data = b"".join([c async for c in chunks])
        self.scanned += 1
        return (
            ScanResult(False, "Eicar-Test-Signature") if self.marker in data else ScanResult(True)
        )


class FakeParser:
    """Parser double: returns a fixed document or raises a queued error."""

    def __init__(self, result: ParsedDocument | None = None) -> None:
        self.result = result or ParsedDocument(
            page_count=1, elements=[ParsedElement(kind="text", text="fake", page=1, section=[])]
        )
        self.errors: list[BaseException] = []
        self.calls: list[str] = []

    async def parse(self, data: bytes, filename: str) -> ParsedDocument:
        self.calls.append(filename)
        if self.errors:
            raise self.errors.pop(0)
        return self.result


class FakePipelineRepo(FakeIngestionRepo):
    """Worker-side lookups by id (PipelineRepository)."""

    async def version_by_id_for_update(self, version_id: uuid.UUID) -> DocumentVersion | None:
        return self.versions_by_id.get(version_id)

    async def version_by_id(self, version_id: uuid.UUID) -> DocumentVersion | None:
        return self.versions_by_id.get(version_id)

    async def document_by_id_for_update(self, document_id: uuid.UUID) -> Document | None:
        return self.documents.get(document_id)

    async def stale_versions(
        self, status: VersionStatus, updated_before: datetime, limit: int
    ) -> list[DocumentVersion]:
        return [
            v
            for v in self.versions_by_id.values()
            if v.status == status
            and v.updated_at < updated_before
            and self.documents[v.document_id].deleted_at is None
        ][:limit]

    async def rejected_since(self, updated_after: datetime, limit: int) -> list[DocumentVersion]:
        return [
            v
            for v in self.versions_by_id.values()
            if v.status == VersionStatus.REJECTED
            and v.quarantine_reason is None
            and v.updated_at >= updated_after
        ][:limit]


class FakeRedactor:
    """Replaces `marker` with `<PERSON>` in element texts and sections."""

    def __init__(self, marker: str = "Alice Example") -> None:
        self.marker = marker

    async def redact(self, document: ParsedDocument) -> Redacted:
        found = any(self.marker in e.text for e in document.elements)
        elements = [
            e.model_copy(
                update={
                    "text": e.text.replace(self.marker, "<PERSON>"),
                    "section": [x.replace(self.marker, "<PERSON>") for x in e.section],
                }
            )
            for e in document.elements
        ]
        return Redacted(
            document=document.model_copy(update={"elements": elements}),
            entities=["PERSON"] if found else [],
        )
