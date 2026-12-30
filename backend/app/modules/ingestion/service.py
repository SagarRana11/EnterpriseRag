"""Ingestion service: upload, versions, listing, download, delete, retry (FR-ING-03,
FR-ING-05, BR-ING-01..04). Callers pass an Admin CurrentUser; tenant comes from it
(NFR-ING-01). `IngestionReader` is the read interface for other modules (FR-ING-16,
NFR-ING-05); it takes a tenant id, not an Admin."""

import logging
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import BinaryIO, Protocol

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.config import Settings
from app.core.logging import security_logger
from app.modules.access.schemas import Classification, Scope
from app.modules.auth.schemas import CurrentUser
from app.modules.ingestion.checks import compute_checks
from app.modules.ingestion.gate import ReviewGate as ReviewGate
from app.modules.ingestion.gate import UnknownCategory as UnknownCategory
from app.modules.ingestion.gate import review_version
from app.modules.ingestion.models import Document, DocumentVersion, Source, VersionStatus

# Re-exported: other modules and the wiring files use these via ingestion.service.
from app.modules.ingestion.notify import (
    NULL_NOTIFIER as NULL_NOTIFIER,
)
from app.modules.ingestion.notify import (
    NULL_STATUS_READER as NULL_STATUS_READER,
)
from app.modules.ingestion.notify import (
    FanOutNotifier as FanOutNotifier,
)
from app.modules.ingestion.notify import (
    IndexNotifier as IndexNotifier,
)
from app.modules.ingestion.notify import (
    IndexStatusReader as IndexStatusReader,
)
from app.modules.ingestion.notify import (
    NullNotifier as NullNotifier,
)
from app.modules.ingestion.notify import (
    notify_activated,
    notify_deleted,
    read_index_summaries,
)
from app.modules.ingestion.pipeline import should_activate
from app.modules.ingestion.repository import IngestionRepository, SqlIngestionRepository
from app.modules.ingestion.review import NotReleasable as NotReleasable
from app.modules.ingestion.review import ReviewedVersions as ReviewedVersions
from app.modules.ingestion.schemas import (
    ActiveParsed,
    DocumentAccess,
    DocumentDetail,
    DocumentOut,
    IndexSummary,
    ParsedDocument,
    ReadyVersionRef,
    ReviewBrief,
    ReviewVersion,
    UploadAccepted,
    VersionOut,
)
from app.modules.ingestion.storage import (
    ObjectNotFoundError,
    ObjectStore,
    open_object_store,
    original_key,
    parsed_key,
)
from app.modules.ingestion.validation import ValidatedUpload

INGEST_JOB = "ingest_version"
ENCRYPT_JOB = "encrypt_originals"
log = logging.getLogger(__name__)


class NotFoundError(LookupError):
    pass


class RetagNotQueued(Exception):
    """The new departments/classification are saved, but the chunk move was not queued."""


class ConflictError(Exception):
    pass


class Enqueuer(Protocol):
    async def enqueue_ingest(self, version_id: uuid.UUID) -> None: ...


def event(name: str, **fields: object) -> None:
    # NFR-ING-04: ids only, never filenames or content.
    security_logger().info(name, extra={k: str(v) for k, v in fields.items()})


def _version_out(v: DocumentVersion, review: ReviewBrief | None = None) -> VersionOut:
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
        injection_risk=v.injection_risk,  # type: ignore[arg-type]  # written from RiskLevel
        injection_reason=v.injection_reason,
        injection_incomplete=bool(v.injection_incomplete),
        injection_reviewed_at=v.injection_reviewed_at,
        created_at=v.created_at,
        updated_at=v.updated_at,
        checks=compute_checks(
            VersionStatus(v.status),
            v.attempts,
            v.error,
            v.quarantine_reason,
            list(v.pii_entities or []),
            v.figures_total,
            v.figures_described,
            v.injection_risk,
            v.injection_reason,
            bool(v.injection_incomplete),
            v.injection_reviewed_at is not None,
            v.current_step,
            bool(v.needs_review) and not v.reviewed,
        ),
        review=review,
    )


Briefs = dict[uuid.UUID, ReviewBrief]


async def _briefs(
    gate: ReviewGate | None, tenant_id: uuid.UUID, versions: list[DocumentVersion]
) -> Briefs:
    ids = [v.id for v in versions if v.needs_review]
    return await gate.briefs(tenant_id, ids) if gate is not None and ids else {}


def _document_out(
    d: Document,
    versions: list[DocumentVersion],
    index: IndexSummary | None = None,
    briefs: Briefs | None = None,
) -> DocumentOut:
    latest = max(versions, key=lambda v: v.version, default=None)
    return DocumentOut(
        id=d.id,
        title=d.title,
        source=Source(d.source).value,
        department_ids=list(d.department_ids),
        classification=Classification(d.classification),
        active_version_id=d.active_version_id,
        category_id=d.category_id,
        latest_version=_version_out(latest, (briefs or {}).get(latest.id)) if latest else None,
        created_by=d.created_by,
        created_at=d.created_at,
        updated_at=d.updated_at,
        **(index.model_dump() if index is not None else {}),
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
    uploaded_by: uuid.UUID | None = None,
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
        uploaded_by=uploaded_by,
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
    access: DocumentAccess,
) -> UploadAccepted:
    """FR-ING-03: new document with version 1 (status pending) and an ingestion job. The
    caller has already checked `access` against the uploader's permissions (FR-ACC-08)."""
    document = Document(
        id=uuid.uuid4(),
        tenant_id=admin.tenant_id,
        title=(title or "").strip()[:500] or upload.filename,
        source=Source.UPLOAD,
        department_ids=list(dict.fromkeys(access.department_ids)),
        classification=access.classification.value,
        category_id=access.category_id,
        created_by=admin.id,
    )
    await repo.add_document(document)
    version = await store_version(
        repo, store, admin.tenant_id, document.id, 1, upload, file, uploaded_by=admin.id
    )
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
    version = await store_version(
        repo, store, admin.tenant_id, document_id, number, upload, file, uploaded_by=admin.id
    )
    event("document_uploaded", user_id=admin.id, document_id=document_id, version_id=version.id)
    await enqueue(enqueuer, version.id)
    return _accepted(version, created=True)


async def document_access(
    repo: IngestionRepository, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> DocumentAccess:
    document = await repo.document(tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    return DocumentAccess(
        department_ids=list(document.department_ids),
        classification=Classification(document.classification),
    )


async def update_access(
    repo: IngestionRepository,
    actor: CurrentUser,
    document_id: uuid.UUID,
    access: DocumentAccess,
    notifier: IndexNotifier = NULL_NOTIFIER,
) -> DocumentAccess:
    """FR-ACC-15: change departments and/or classification; chunking then moves the stored
    chunks (no re-embedding). The caller has checked the actor's permissions."""
    document = await repo.document_for_update(actor.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    document.department_ids = list(dict.fromkeys(access.department_ids))
    document.classification = access.classification.value
    await repo.commit()
    event("document_access_changed", user_id=actor.id, document_id=document_id)
    try:
        await notifier.document_retagged(actor.tenant_id, document_id)
    except Exception as exc:
        # Until the chunks move, the old departments still find this document (BR-ACC-01), and
        # no sweep retries the move. So the caller is told, and re-sending the change retries.
        log.warning("retag_notify_failed", extra={"document_id": str(document_id)})
        raise RetagNotQueued(document_id) from exc
    return access


async def list_documents(
    repo: IngestionRepository,
    admin: CurrentUser,
    scope: Scope,
    status_reader: IndexStatusReader = NULL_STATUS_READER,
    gate: ReviewGate | None = None,
) -> list[DocumentOut]:
    """Only documents inside the caller's scope (BR-ACC-01)."""
    documents = [
        d
        for d in await repo.list_documents(admin.tenant_id)
        if scope.allows(list(d.department_ids), d.classification)
    ]
    ids = [d.id for d in documents]
    versions = await repo.versions(admin.tenant_id, ids)
    index = await read_index_summaries(status_reader, admin.tenant_id, ids)
    by_doc: dict[uuid.UUID, list[DocumentVersion]] = {}
    for v in versions:
        by_doc.setdefault(v.document_id, []).append(v)
    briefs = await _briefs(gate, admin.tenant_id, versions)
    return [_document_out(d, by_doc.get(d.id, []), index.get(d.id), briefs) for d in documents]


async def get_document(
    repo: IngestionRepository,
    admin: CurrentUser,
    document_id: uuid.UUID,
    status_reader: IndexStatusReader = NULL_STATUS_READER,
    gate: ReviewGate | None = None,
) -> DocumentDetail:
    document = await repo.document(admin.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    versions = await repo.versions(admin.tenant_id, [document_id])
    index = await read_index_summaries(status_reader, admin.tenant_id, [document_id])
    briefs = await _briefs(gate, admin.tenant_id, versions)
    out = _document_out(document, versions, index.get(document_id), briefs)
    return DocumentDetail(
        **out.model_dump(),
        versions=[_version_out(v, briefs.get(v.id)) for v in versions],
    )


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


async def get_parsed(
    repo: IngestionRepository,
    store: ObjectStore,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> ParsedDocument:
    """FR-ING-18 (D-0067): a version's redacted parsed.json for the Admin. Missing (not
    parsed yet, rejected, failed) or unreadable → NotFoundError."""
    version = await repo.version(admin.tenant_id, document_id, version_id)
    # Rejected output is withdrawn even if deleting its object failed (D-0050).
    if version is None or VersionStatus(version.status) == VersionStatus.REJECTED:
        raise NotFoundError(version_id)
    try:
        raw = await store.get_bytes(parsed_key(admin.tenant_id, document_id, version.version))
        return ParsedDocument.model_validate_json(raw)
    except (ObjectNotFoundError, ValidationError):
        raise NotFoundError(version_id) from None


async def drop_copies(gate: ReviewGate | None, versions: list[ReviewVersion]) -> None:
    """BR-PII-07. A failure is repaired by the privacy sweep, which also looks for reviews of
    deleted documents."""
    if gate is None or not versions:
        return
    try:
        await gate.drop(versions)
    except Exception as exc:
        log.warning("review_drop_failed", extra={"error": type(exc).__name__})


async def delete_document(
    repo: IngestionRepository,
    admin: CurrentUser,
    document_id: uuid.UUID,
    notifier: IndexNotifier = NULL_NOTIFIER,
    gate: ReviewGate | None = None,
) -> None:
    """BR-ING-04: only an Admin deletes, and only here. Soft delete; objects are kept."""
    document = await repo.document_for_update(admin.tenant_id, document_id)
    if document is None:
        raise NotFoundError(document_id)
    document.deleted_at = datetime.now(UTC)
    copies = [
        review_version(document, v)
        for v in await repo.versions(admin.tenant_id, [document_id])
        if v.needs_review
    ]
    await repo.commit()
    event("document_deleted", user_id=admin.id, document_id=document_id)
    await drop_copies(gate, copies)
    await notify_deleted(notifier, admin.tenant_id, document_id)  # FR-CHK-02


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


ADMIN_QUARANTINE_REASON = "Admin quarantined a suspicious version"


async def quarantine_suspicious(
    repo: IngestionRepository,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    notifier: IndexNotifier = NULL_NOTIFIER,
) -> VersionOut:
    """FR-INJ-11: an Admin quarantines a `ready` version rated suspicious. If it was active,
    the newest other `ready` version becomes active (none → the document is unindexed); it then
    follows the quarantine decision flow (FR-ING-10)."""
    version = await repo.version_for_update(admin.tenant_id, document_id, version_id)
    if version is None:
        await repo.rollback()
        raise NotFoundError(version_id)
    if version.status != VersionStatus.READY or version.injection_risk != "suspicious":
        await repo.rollback()
        raise ConflictError("only ready versions rated suspicious can be quarantined")
    document = await repo.document_for_update(admin.tenant_id, document_id)
    if document is None:
        await repo.rollback()
        raise NotFoundError(document_id)
    version.status = VersionStatus.QUARANTINED
    version.quarantine_reason = ADMIN_QUARANTINE_REASON
    version.injection_reviewed_at = None  # FR-RRV-08
    version.injection_reviewed_by = None
    changed = document.active_version_id == version.id
    if changed:
        others = [
            v
            for v in await repo.versions(admin.tenant_id, [document_id])
            if v.id != version.id and v.status == VersionStatus.READY
        ]
        document.active_version_id = max(others, key=lambda v: v.version).id if others else None
    out = _version_out(version)
    await repo.commit()
    event(
        "suspicious_quarantined",
        user_id=admin.id,
        document_id=document_id,
        version_id=version_id,
    )
    if changed:
        await notify_activated(notifier, admin.tenant_id, document_id)  # FR-CHK-01
    return out


async def mark_safe(
    repo: IngestionRepository,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> VersionOut:
    """FR-RRV-01..03: a manager clears the suspicious flag. The finding, the status and the
    index stay as they are."""
    version = await repo.version_for_update(admin.tenant_id, document_id, version_id)
    if version is None:
        await repo.rollback()
        raise NotFoundError(version_id)
    if (
        version.status != VersionStatus.READY
        or version.injection_risk != "suspicious"
        or version.quarantine_reason is not None  # FR-RRV-02: already decided
        or version.injection_reviewed_at is not None
    ):
        await repo.rollback()
        raise ConflictError("only ready versions awaiting review can be marked safe")
    version.injection_reviewed_at = datetime.now(UTC)
    version.injection_reviewed_by = admin.id
    out = _version_out(version)
    await repo.commit()
    event(
        "suspicious_marked_safe",
        user_id=admin.id,
        document_id=document_id,
        version_id=version_id,
    )
    return out


async def decide_quarantine(
    repo: IngestionRepository,
    store: ObjectStore,
    admin: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    approve: bool,
    notifier: IndexNotifier = NULL_NOTIFIER,
    gate: ReviewGate | None = None,
) -> VersionOut:
    """FR-ING-10 (D-0039): approve → `ready` (active if newest, FR-ING-04), or the review step
    when nobody approved its text yet (FR-PII-12); reject → `rejected`, original kept,
    parsed.json deleted (D-0050)."""
    version = await repo.version_for_update(admin.tenant_id, document_id, version_id)
    if version is None:
        await repo.rollback()
        raise NotFoundError(version_id)
    if version.status != VersionStatus.QUARANTINED:
        await repo.rollback()
        raise ConflictError("only quarantined versions can be decided")
    activated = False
    held: ReviewVersion | None = None
    review = not version.reviewed and (
        bool(version.needs_review) or (gate is not None and gate.enabled)
    )
    if approve and review:
        found = await repo.document(admin.tenant_id, document_id)
        if found is None or gate is None:
            await repo.rollback()
            raise NotFoundError(document_id)
        # First the review, then the status: a version never waits without one.
        await gate.resume(review_version(found, version))
        version.status = VersionStatus.AWAITING_REVIEW
        version.needs_review = True
    elif approve:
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
            activated = True
    else:
        version.status = VersionStatus.REJECTED
        found = await repo.document(admin.tenant_id, document_id) if version.needs_review else None
        held = review_version(found, version) if found is not None else None
    out = _version_out(version)
    await repo.commit()
    event(
        "quarantine_decision",
        user_id=admin.id,
        document_id=document_id,
        version_id=version_id,
        decision="approve" if approve else "reject",
    )
    if activated:
        await notify_activated(notifier, admin.tenant_id, document_id)  # FR-CHK-01
    if not approve:
        key = parsed_key(version.tenant_id, version.document_id, version.version)
        try:
            await store.delete(key)
        except Exception:
            # Unreachable downstream anyway: only `ready` versions are read (BR-ING-03).
            log.warning("parsed_delete_failed", extra={"version_id": str(version_id)})
        if held is not None:
            await drop_copies(gate, [held])
    return out


READY_PAGE = 500
_UTC_MIN = datetime.min.replace(tzinfo=UTC)
_NIL = uuid.UUID(int=0)


def overlap_cursor(
    after: tuple[datetime, uuid.UUID] | None, lag: timedelta
) -> tuple[datetime, uuid.UUID] | None:
    """Cursor moved back by `lag`, for the FR-ING-16 feed contract (see IngestionReader)."""
    if after is None:
        return None
    if after[0] - _UTC_MIN <= lag:
        return None
    return (after[0] - lag, _NIL)


async def _ready_versions(
    repo: IngestionRepository,
    tenant_id: uuid.UUID,
    after: tuple[datetime, uuid.UUID] | None,
    limit: int,
) -> list[ReadyVersionRef]:
    rows = await repo.active_versions(tenant_id, after, max(1, min(limit, READY_PAGE)))
    return [
        ReadyVersionRef(
            document_id=d.id,
            version_id=v.id,
            version=v.version,
            changed_at=d.updated_at,
            department_ids=list(d.department_ids),
            classification=Classification(d.classification),
        )
        for d, v in rows
    ]


async def _active_version(
    repo: IngestionRepository, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> ReadyVersionRef | None:
    document = await repo.document(tenant_id, document_id)
    if document is None or document.active_version_id is None:
        return None
    version = await repo.version(tenant_id, document_id, document.active_version_id)
    if version is None:
        return None
    return ReadyVersionRef(
        document_id=document_id,
        version_id=version.id,
        version=version.version,
        changed_at=document.updated_at,
        department_ids=list(document.department_ids),
        classification=Classification(document.classification),
    )


async def _active_parsed(
    repo: IngestionRepository,
    store: ObjectStore,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
) -> ActiveParsed | None:
    document = await repo.document(tenant_id, document_id)
    if document is None or document.active_version_id is None:
        return None
    version = await repo.version(tenant_id, document_id, document.active_version_id)
    if version is None:
        return None
    try:
        raw = await store.get_bytes(parsed_key(tenant_id, document_id, version.version))
        parsed = ParsedDocument.model_validate_json(raw)
    except ObjectNotFoundError:
        log.warning("parsed_missing", extra={"version_id": str(version.id)})
        return None
    except ValidationError:
        log.error("parsed_corrupt", extra={"version_id": str(version.id)})
        return None
    return ActiveParsed(
        document_id=document_id,
        version_id=version.id,
        version=version.version,
        title=document.title,
        filename=version.filename,
        mime_type=version.mime_type,
        source=Source(document.source).value,
        parsed=parsed,
        department_ids=list(document.department_ids),
        classification=Classification(document.classification),
    )


class IngestionReader:
    """FR-ING-16 read interface for other modules (NFR-ING-05): built from the engine and
    settings, takes only ids, so callers import nothing internal to ingestion.

    Feed contract for `list_ready_versions`: rows come oldest change first after the cursor
    (`changed_at`, `document_id`) of the last row read (all if None). `changed_at` is the
    transaction start time, so a slow transaction can commit a row older than a cursor
    already passed: callers re-read with `overlap_cursor(cursor, lag)` (lag > longest
    ingestion transaction), page forward until a page comes back short, and dedupe on
    `version_id` (TD-0037). A document also reappears
    on any document update, not only a new active version. Deleted documents simply stop
    appearing; how deletions reach chunking is TBD - Requires confirmation (TD-0037).
    `get_active_parsed` returns None when the document is missing, deleted, in another
    tenant, has no active version, or its parsed.json is missing or corrupt."""

    def __init__(self, engine: AsyncEngine, settings: Settings) -> None:
        self._engine = engine
        self._store = open_object_store(settings)

    async def document_exists(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> bool:
        """Live (not deleted) document of this tenant."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return (
                await SqlIngestionRepository(session).document(tenant_id, document_id) is not None
            )

    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None:
        """Active version of a live document, without reading parsed.json (spec 004:
        tells a deleted or version-less document apart from unreadable parsed output)."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return await _active_version(SqlIngestionRepository(session), tenant_id, document_id)

    async def is_current(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID, scope: Scope
    ) -> bool:
        """BR-TSQ-01, BR-GRF-02: data derived from this version may be shown to the caller:
        the document is live, the version is still the active one, and its departments and
        classification are inside the scope now. Derived stores can lag behind; this cannot."""
        ref = await self.get_active_version(tenant_id, document_id)
        return (
            ref is not None
            and ref.version_id == version_id
            and scope.allows(ref.department_ids, ref.classification.value)
        )

    async def reviewed(
        self, tenant_id: uuid.UUID, refs: Sequence[tuple[uuid.UUID, int]]
    ) -> frozenset[tuple[uuid.UUID, int]]:
        """FR-PII-28 (`core.guardrails.kept.Reviewed`): the versions released through review."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return await SqlIngestionRepository(session).reviewed(tenant_id, refs)

    async def get_document_access(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentAccess | None:
        """FR-ACC-15: departments and classification of a live document, else None."""
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            try:
                return await document_access(
                    SqlIngestionRepository(session), tenant_id, document_id
                )
            except NotFoundError:
                return None

    async def get_active_parsed(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ActiveParsed | None:
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return await _active_parsed(
                SqlIngestionRepository(session), self._store, tenant_id, document_id
            )

    async def list_ready_versions(
        self,
        tenant_id: uuid.UUID,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int = READY_PAGE,
    ) -> list[ReadyVersionRef]:
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            return await _ready_versions(SqlIngestionRepository(session), tenant_id, after, limit)


class DepartmentPurger:
    """`access.service.DocumentPurger` (FR-ACC-16): a purged department is removed from its
    documents and Drive folders; documents that belonged to it alone are deleted (soft delete,
    BR-ING-04: originals are kept), and a Drive folder left with no department is removed so
    its next sync cannot create documents that belong nowhere."""

    def __init__(
        self,
        engine: AsyncEngine,
        notifier: IndexNotifier = NULL_NOTIFIER,
        gate: Callable[[], ReviewGate | None] = lambda: None,
    ) -> None:
        self._engine = engine
        self._notifier = notifier
        self._gate = gate  # looked up late: the review step itself needs the access service

    async def purge_department(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        deleted: list[uuid.UUID] = []
        copies: list[ReviewVersion] = []
        async with AsyncSession(self._engine, expire_on_commit=False) as session:
            repo = SqlIngestionRepository(session)
            for document in await repo.list_documents(tenant_id):
                if department_id not in document.department_ids:
                    continue
                rest = [d for d in document.department_ids if d != department_id]
                document.department_ids = rest
                if not rest:
                    document.deleted_at = datetime.now(UTC)
                    deleted.append(document.id)
                    copies += [
                        review_version(document, v)
                        for v in await repo.versions(tenant_id, [document.id])
                        if v.needs_review
                    ]
            for folder in await repo.folders(tenant_id):
                if department_id not in folder.department_ids:
                    continue
                folder.department_ids = [d for d in folder.department_ids if d != department_id]
                if not folder.department_ids:
                    await repo.delete_folder(folder)
            await repo.commit()
        event("department_documents_purged", department_id=department_id, deleted=len(deleted))
        await drop_copies(self._gate(), copies)
        for document_id in deleted:
            await notify_deleted(self._notifier, tenant_id, document_id)
