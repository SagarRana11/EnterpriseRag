"""In-memory fakes for ingestion unit tests (plan: one fake per adapter)."""

import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import BinaryIO

from app.modules.access.schemas import Classification, Scope, ScopeEntry
from app.modules.ingestion.gdrive import (
    FOLDER_MIME,
    DriveFile,
    DriveFileTooLargeError,
    DriveNotFoundError,
    OAuthGrant,
    TokenRevokedError,
)
from app.modules.ingestion.models import (
    ConnectionStatus,
    Document,
    DocumentVersion,
    GdriveConnection,
    GdriveFolder,
    Source,
    VersionStatus,
)
from app.modules.ingestion.redaction import Redacted
from app.modules.ingestion.scanners import ScannerUnavailableError, ScanResult
from app.modules.ingestion.schemas import DocumentAccess, ParsedDocument, ParsedElement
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


# Spec 013: the department every test document belongs to unless a test says otherwise.
DEPT = uuid.UUID("00000000-0000-0000-0000-0000000000d1")
ACCESS = DocumentAccess(department_ids=[DEPT], classification=Classification.INTERNAL)
SCOPE = Scope(entries=(ScopeEntry(department_id=DEPT, classifications=tuple(Classification)),))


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
        # Server defaults of the real table.
        if document.department_ids is None:
            document.department_ids = []
        if document.classification is None:
            document.classification = "internal"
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

    async def active_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int | None
    ) -> list[tuple[Document, DocumentVersion]]:
        rows = [
            (d, self.versions_by_id[d.active_version_id])
            for d in self.documents.values()
            if d.tenant_id == tenant_id
            and d.deleted_at is None
            and d.active_version_id is not None
            and (after is None or (d.updated_at, d.id) > after)
        ]
        return sorted(rows, key=lambda r: (r[0].updated_at, r[0].id))[:limit]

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

    async def version_ids_after(self, after: uuid.UUID | None, limit: int) -> list[uuid.UUID]:
        ids = sorted(self.versions_by_id)
        return [i for i in ids if after is None or i > after][:limit]

    async def rejected_since(self, updated_after: datetime, limit: int) -> list[DocumentVersion]:
        return [
            v
            for v in self.versions_by_id.values()
            if v.status == VersionStatus.REJECTED
            and v.quarantine_reason is None
            and not v.needs_review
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


class FakeGdriveRepo(FakeIngestionRepo):
    """In-memory GdriveRepository (one connection per tenant, folders cascade)."""

    def __init__(self) -> None:
        super().__init__()
        self.connections: dict[uuid.UUID, GdriveConnection] = {}
        self.folder_rows: dict[uuid.UUID, GdriveFolder] = {}

    async def connection(self, tenant_id: uuid.UUID) -> GdriveConnection | None:
        return self.connections.get(tenant_id)

    async def add_connection(self, connection: GdriveConnection) -> None:
        connection.created_at = connection.created_at or datetime.now(UTC)
        self.connections[connection.tenant_id] = connection

    async def delete_connection(self, tenant_id: uuid.UUID) -> bool:
        c = self.connections.pop(tenant_id, None)
        if c is None:
            return False
        for fid in [f.id for f in self.folder_rows.values() if f.connection_id == c.id]:
            del self.folder_rows[fid]
        return True

    async def folders(self, tenant_id: uuid.UUID) -> list[GdriveFolder]:
        return [f for f in self.folder_rows.values() if f.tenant_id == tenant_id]

    async def add_folder(self, folder: GdriveFolder) -> None:
        if folder.department_ids is None:
            folder.department_ids = [DEPT]
        if folder.classification is None:
            folder.classification = "internal"
        self.folder_rows[folder.id] = folder

    async def folder(self, tenant_id: uuid.UUID, folder_row_id: uuid.UUID) -> GdriveFolder | None:
        f = self.folder_rows.get(folder_row_id)
        return f if f and f.tenant_id == tenant_id else None

    async def folder_by_drive_id(self, tenant_id: uuid.UUID, folder_id: str) -> GdriveFolder | None:
        return next(
            (
                f
                for f in self.folder_rows.values()
                if f.tenant_id == tenant_id and f.folder_id == folder_id
            ),
            None,
        )

    async def delete_folder(self, folder: GdriveFolder) -> None:
        self.folder_rows.pop(folder.id, None)

    async def drive_document_for_update(
        self, tenant_id: uuid.UUID, file_id: str
    ) -> Document | None:
        return next(
            (
                d
                for d in self.documents.values()
                if d.tenant_id == tenant_id
                and d.source == Source.GDRIVE
                and d.source_ref == file_id
            ),
            None,
        )

    async def tenants_due_for_sync(self, synced_before: datetime) -> list[uuid.UUID]:
        active = {
            c.id: t for t, c in self.connections.items() if c.status == ConnectionStatus.ACTIVE
        }
        return sorted(
            {
                active[f.connection_id]
                for f in self.folder_rows.values()
                if f.connection_id in active
                and (f.last_synced_at is None or f.last_synced_at < synced_before)
            },
            key=str,
        )


def drive_file(
    file_id: str,
    name: str,
    content: bytes = b"",
    mime: str = "text/plain",
    md5: str | None = "auto",
    modified: str = "2026-12-01T00:00:00Z",
) -> DriveFile:
    import hashlib

    native = mime.startswith("application/vnd.google-apps")
    return DriveFile(
        id=file_id,
        name=name,
        mime_type=mime,
        size=None if native else len(content),
        md5=None if native else (hashlib.md5(content).hexdigest() if md5 == "auto" else md5),  # noqa: S324  # Drive's checksum
        modified_time=modified,
    )


class FakeDrive:
    """Fake DriveClient: a tree of folders and files with bytes per file id."""

    def __init__(self) -> None:
        self.tree: dict[str, list[DriveFile]] = {}
        self.content: dict[str, bytes] = {}
        self.downloads: list[str] = []
        self.revoked = False

    def folder_node(self, folder_id: str, name: str = "Folder") -> DriveFile:
        self.tree.setdefault(folder_id, [])
        return DriveFile(folder_id, name, FOLDER_MIME, None, None, "")

    def put(self, parent: str, file: DriveFile, content: bytes = b"") -> None:
        self.tree.setdefault(parent, [])
        self.tree[parent] = [f for f in self.tree[parent] if f.id != file.id] + [file]
        if not file.is_folder:
            self.content[file.id] = content

    def _check(self) -> None:
        if self.revoked:
            raise TokenRevokedError

    async def folder(self, folder_id: str) -> DriveFile:
        self._check()
        if folder_id not in self.tree:
            raise DriveNotFoundError
        return DriveFile(folder_id, f"name-{folder_id}", FOLDER_MIME, None, None, "")

    async def file(self, file_id: str) -> DriveFile:
        self._check()
        for files in self.tree.values():
            for f in files:
                if f.id == file_id:
                    return f
        raise DriveNotFoundError

    async def children(self, folder_id: str) -> list[DriveFile]:
        self._check()
        if folder_id not in self.tree:
            raise DriveNotFoundError
        return list(self.tree[folder_id])

    async def download(self, file: DriveFile, dest: BinaryIO, max_bytes: int) -> None:
        self._check()
        data = self.content[file.id]
        if len(data) > max_bytes:
            raise DriveFileTooLargeError
        self.downloads.append(file.id)
        dest.write(data)


class FakeOAuth:
    def __init__(self, grant: OAuthGrant | None = None) -> None:
        self.grant = grant or OAuthGrant("refresh-secret-token", "admin@drive.example")
        self.exchanged: list[tuple[str, str]] = []

    def authorization_url(self, state: str, code_verifier: str) -> str:
        return f"https://accounts.example/auth?state={state}"

    async def exchange(self, code: str, code_verifier: str) -> OAuthGrant:
        if code == "bad":
            raise ValueError("invalid_grant")
        self.exchanged.append((code, code_verifier))
        return self.grant


class FakeStates:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, str]] = {}
        self.ttls: dict[str, int] = {}

    async def put(self, key: str, value: dict[str, str], ttl_s: int) -> None:
        self.data[key], self.ttls[key] = dict(value), ttl_s

    async def pop(self, key: str) -> dict[str, str] | None:
        return self.data.pop(key, None)


class FakeSyncEnqueuer:
    def __init__(self) -> None:
        self.tenants: list[uuid.UUID] = []
        self.imports: list[tuple[uuid.UUID, list[str]]] = []
        self.accept = True

    async def enqueue_sync(self, tenant_id: uuid.UUID) -> None:
        self.tenants.append(tenant_id)

    async def enqueue_import(
        self, tenant_id: uuid.UUID, file_ids: list[str], access: DocumentAccess
    ) -> bool:
        self.imports.append((tenant_id, file_ids))
        self.import_access = access
        return self.accept


class FakeRedisHash:
    """The Redis hash commands RedisImportLog uses, with the bytes redis-py returns."""

    def __init__(self) -> None:
        self.data: dict[str, dict[bytes, bytes]] = {}
        self.ttls: dict[str, int] = {}

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.data.setdefault(key, {}).update({k.encode(): v.encode() for k, v in mapping.items()})

    async def expire(self, key: str, ttl_s: int) -> None:
        self.ttls[key] = ttl_s

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        return dict(self.data.get(key, {}))
