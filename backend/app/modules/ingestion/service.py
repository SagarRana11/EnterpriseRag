"""Ingestion service: upload, versions, listing, download, delete, retry (FR-ING-03,
FR-ING-05, BR-ING-01..04). Callers pass an Admin CurrentUser; tenant comes from it
(NFR-ING-01). The public read interface for other modules is added in Ingestion/012."""

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import BinaryIO, Protocol

from app.core.logging import security_logger
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.models import Document, DocumentVersion, Source, VersionStatus
from app.modules.ingestion.pipeline import should_activate
from app.modules.ingestion.repository import IngestionRepository
from app.modules.ingestion.schemas import DocumentDetail, DocumentOut, UploadAccepted, VersionOut
from app.modules.ingestion.storage import (
    ObjectNotFoundError,
    ObjectStore,
    original_key,
    parsed_key,
)
from app.modules.ingestion.validation import ValidatedUpload

INGEST_JOB = "ingest_version"
log = logging.getLogger(__name__)


class NotFoundError(LookupError):
    pass


class ConflictError(Exception):
    pass


class Enqueuer(Protocol):
    async def enqueue_ingest(self, version_id: uuid.UUID) -> None: ...


def event(name: str, **fields: object) -> None:
    # NFR-ING-04: ids only, never filenames or content.
    security_logger().info(name, extra={k: str(v) for k, v in fields.items()})


def _version_out(v: DocumentVersion) -> VersionOut:
    return VersionOut(
        id=v.id,
        document_id=v.document_id,
        version=v.version,
        filename=v.filename,
        mime_type=v.mime_type,
        size_bytes=v.size_bytes,
        sha256=v.sha256,
        status=VersionStatus(v.status).value,
        error=v.error,
        attempts=v.attempts,
        pii_entities=list(v.pii_entities or []),
        quarantine_reason=v.quarantine_reason,
        created_at=v.created_at,
        updated_at=v.updated_at,
    )


def _document_out(d: Document, versions: list[DocumentVersion]) -> DocumentOut:
    latest = max(versions, key=lambda v: v.version, default=None)
    return DocumentOut(
        id=d.id,
        title=d.title,
        source=Source(d.source).value,
        active_version_id=d.active_version_id,
        latest_version=_version_out(latest) if latest else None,
        created_by=d.created_by,
        created_at=d.created_at,
        updated_at=d.updated_at,
    )


def _accepted(v: DocumentVersion, created: bool) -> UploadAccepted:
    return UploadAccepted(
        document_id=v.document_id,
        version_id=v.id,
        version=v.version,
        status=VersionStatus(v.status).value,
        created=created,
    )


async def enqueue(enqueuer: Enqueuer, version_id: uuid.UUID) -> None:
    # D-0045: the version is committed; a failed enqueue leaves it `pending` for the sweep.
    try:
        await enqueuer.enqueue_ingest(version_id)
    except Exception:
        log.warning("ingest_enqueue_failed", extra={"version_id": str(version_id)})


async def store_version(
    repo: IngestionRepository,
    store: ObjectStore,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    number: int,
    upload: ValidatedUpload,
    file: BinaryIO,
    source_revision: str | None = None,
) -> DocumentVersion:
    key = original_key(tenant_id, document_id, number)
    version = DocumentVersion(
        id=uuid.uuid4(),
        tenant_id=tenant_id,
        document_id=document_id,
        version=number,
        object_key=key,
        filename=upload.filename,
        mime_type=upload.mime_type,
        size_bytes=upload.size_bytes,
        sha256=upload.sha256,
        status=VersionStatus.PENDING,
        attempts=0,
        pii_entities=[],
        source_revision=source_revision,
    )
    await repo.add_version(version)
    try:
        await store.put_stream(key, file, upload.mime_type)
        await repo.commit()
    except Exception:
        await store.delete(key)  # no orphan or partial object without a row
        raise
    return version


async def upload_document(
    repo: IngestionRepository,
    store: ObjectStore,
    enqueuer: Enqueuer,
    admin: CurrentUser,
    title: str | None,
    upload: ValidatedUpload,
    file: BinaryIO,
) -> UploadAccepted:
    """FR-ING-03: new document with version 1 (status pending) and an ingestion job."""
    document = Document(
        id=uuid.uuid4(),
        tenant_id=admin.tenant_id,
        title=(title or "").strip()[:500] or upload.filename,
        source=Source.UPLOAD,
        created_by=admin.id,
    )
    await repo.add_document(document)
    version = await store_version(repo, store, admin.tenant_id, document.id, 1, upload, file)
    event("document_uploaded", user_id=admin.id, document_id=document.id, version_id=version.id)
    await enqueue(enqueuer, version.id)
    return _accepted(version, created=True)


async def upload_version(
    repo: IngestionRepository,
    store: ObjectStore,
    enqueuer: Enqueuer,
    admin: CurrentUser,
    document_id: uuid.UUID,
    upload: ValidatedUpload,
    file: BinaryIO,
) -> UploadAccepted:
    """BR-ING-02: version N+1; identical sha256 to the latest version returns it unchanged,
    whatever its status, including rejected or quarantined (D-0046)."""
    document = await repo.document_for_update(admin.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    existing = await repo.versions(admin.tenant_id, [document_id])
    latest = max(existing, key=lambda v: v.version, default=None)
    if latest is not None and latest.sha256 == upload.sha256:
        result = _accepted(latest, created=False)  # before rollback expires the row
        await repo.rollback()  # release the row lock
        return result
    number = latest.version + 1 if latest else 1
    version = await store_version(repo, store, admin.tenant_id, document_id, number, upload, file)
    event("document_uploaded", user_id=admin.id, document_id=document_id, version_id=version.id)
    await enqueue(enqueuer, version.id)
    return _accepted(version, created=True)


async def list_documents(repo: IngestionRepository, admin: CurrentUser) -> list[DocumentOut]:
    documents = await repo.list_documents(admin.tenant_id)
    versions = await repo.versions(admin.tenant_id, [d.id for d in documents])
    by_doc: dict[uuid.UUID, list[DocumentVersion]] = {}
    for v in versions:
        by_doc.setdefault(v.document_id, []).append(v)
    return [_document_out(d, by_doc.get(d.id, [])) for d in documents]


async def get_document(
    repo: IngestionRepository, admin: CurrentUser, document_id: uuid.UUID
) -> DocumentDetail:
    document = await repo.document(admin.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    versions = await repo.versions(admin.tenant_id, [document_id])
    out = _document_out(document, versions)
    return DocumentDetail(**out.model_dump(), versions=[_version_out(v) for v in versions])


async def open_original(
    repo: IngestionRepository,
    store: ObjectStore,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> tuple[VersionOut, AsyncIterator[bytes]]:
    """FR-ING-05: original bytes of any kept version (AC-ING-06). Missing → NotFoundError
    before streaming starts."""
    version = await repo.version(admin.tenant_id, document_id, version_id)
    if version is None:
        raise NotFoundError(version_id)
    try:
        stream = await store.open_stream(version.object_key)
    except ObjectNotFoundError:
        # Rejected versions have their object deleted (FR-ING-08).
        raise NotFoundError(version_id) from None
    return _version_out(version), stream


async def delete_document(
    repo: IngestionRepository, admin: CurrentUser, document_id: uuid.UUID
) -> None:
    """BR-ING-04: only an Admin deletes, and only here. Soft delete; objects are kept."""
    document = await repo.document_for_update(admin.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    document.deleted_at = datetime.now(UTC)
    await repo.commit()
    event("document_deleted", user_id=admin.id, document_id=document_id)


async def retry_version(
    repo: IngestionRepository,
    enqueuer: Enqueuer,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> UploadAccepted:
    """FR-ING-05: re-trigger a `failed` version; it restarts as `pending` with fresh attempts."""
    version = await repo.version_for_update(admin.tenant_id, document_id, version_id)
    if version is None:
        raise NotFoundError(version_id)
    if version.status != VersionStatus.FAILED:
        await repo.rollback()
        raise ConflictError("only failed versions can be retried")
    version.status = VersionStatus.PENDING
    version.attempts = 0
    version.error = None
    await repo.commit()
    event("ingestion_retried", user_id=admin.id, document_id=document_id, version_id=version_id)
    await enqueue(enqueuer, version.id)
    return _accepted(version, created=False)


async def decide_quarantine(
    repo: IngestionRepository,
    store: ObjectStore,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    approve: bool,
) -> VersionOut:
    """FR-ING-10 (D-0039): approve → `ready` (active if newest, FR-ING-04); reject →
    `rejected`, original kept, parsed.json deleted (D-0050)."""
    version = await repo.version_for_update(admin.tenant_id, document_id, version_id)
    if version is None:
        await repo.rollback()
        raise NotFoundError(version_id)
    if version.status != VersionStatus.QUARANTINED:
        await repo.rollback()
        raise ConflictError("only quarantined versions can be decided")
    if approve:
        # Same lock order as the pipeline: version, then document.
        document = await repo.document_for_update(admin.tenant_id, document_id)
        if document is None:
            await repo.rollback()
            raise NotFoundError(document_id)
        current = (
            await repo.version(admin.tenant_id, document_id, document.active_version_id)
            if document.active_version_id
            else None
        )
        version.status = VersionStatus.READY
        if should_activate(current, version):
            document.active_version_id = version.id
    else:
        version.status = VersionStatus.REJECTED
    out = _version_out(version)
    await repo.commit()
    event(
        "quarantine_decision",
        user_id=admin.id,
        document_id=document_id,
        version_id=version_id,
        decision="approve" if approve else "reject",
    )
    if not approve:
        key = parsed_key(version.tenant_id, version.document_id, version.version)
        try:
            await store.delete(key)
        except Exception:
            # Unreachable downstream anyway: only `ready` versions are read (BR-ING-03).
            log.warning("parsed_delete_failed", extra={"version_id": str(version_id)})
    return out
