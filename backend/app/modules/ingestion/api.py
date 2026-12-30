"""HTTP routes for the ingestion module (FR-ING-03, FR-ING-05). Document routes are open to
users by department and role (spec 013, D-0126): reading needs the document in the caller's
scope, changing it needs Dept Admin of its departments or Super Admin, uploading needs the
tag permission (FR-ACC-08). Drive connector routes stay Super Admin only."""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, StreamingResponse
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.queue import get_queue
from app.modules.access.schemas import Classification
from app.modules.access.service import AccessDenied, AccessService, get_access
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import get_settings, require_admin, require_user
from app.modules.ingestion import connectors, service
from app.modules.ingestion.gdrive import (
    DriveClientFactory,
    GoogleOAuthClient,
    OAuthClient,
    TokenCipher,
    google_drive_factory,
)
from app.modules.ingestion.imports import RedisImportLog
from app.modules.ingestion.repository import (
    GdriveRepository,
    IngestionRepository,
    SqlIngestionRepository,
)
from app.modules.ingestion.schemas import (
    DocumentAccess,
    DocumentAccessIn,
    DocumentDetail,
    DocumentOut,
    DriveItemOut,
    GdriveAuthUrl,
    GdriveConnectionOut,
    GdriveFolderIn,
    GdriveFolderOut,
    GdriveImportIn,
    GdriveImportOut,
    ParsedDocument,
    QuarantineDecision,
    SyncAccepted,
    UploadAccepted,
    VersionOut,
)
from app.modules.ingestion.storage import ObjectStore
from app.modules.ingestion.validation import UploadRejectedError, ValidatedUpload, validate_upload

log = logging.getLogger(__name__)

# Each route names its own guard (Reader / Manager / Uploader below).
router = APIRouter(prefix="/documents", tags=["ingestion"], dependencies=[Depends(require_user)])


async def get_repo(request: Request) -> AsyncIterator[IngestionRepository]:
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlIngestionRepository(session)


def get_store(request: Request) -> ObjectStore:
    store: ObjectStore = request.app.state.object_store
    return store


class ArqEnqueuer:
    """Opens the Arq pool only when a job is sent, so Redis being down fails just the enqueue
    (D-0045), not the upload."""

    def __init__(self, request: Request) -> None:
        self._request = request

    async def enqueue_ingest(self, version_id: uuid.UUID) -> None:
        queue = await get_queue(self._request)
        # Job id per version: a duplicate enqueue while one is queued is a no-op in Arq.
        await queue.enqueue_job(service.INGEST_JOB, str(version_id), _job_id=f"ingest:{version_id}")


def get_enqueuer(request: Request) -> service.Enqueuer:
    return ArqEnqueuer(request)


def get_index_notifier(request: Request) -> service.IndexNotifier:
    # Set by main.py (chunking implementation); absent in tests that build their own app.
    notifier: service.IndexNotifier = getattr(
        request.app.state, "index_notifier", service.NULL_NOTIFIER
    )
    return notifier


Repo = Annotated[IngestionRepository, Depends(get_repo)]
Store = Annotated[ObjectStore, Depends(get_store)]
Queue = Annotated[service.Enqueuer, Depends(get_enqueuer)]
Notifier = Annotated[service.IndexNotifier, Depends(get_index_notifier)]


def get_index_status_reader(request: Request) -> service.IndexStatusReader:
    # Set by main.py (chunking implementation, FR-CHK-09).
    reader: service.IndexStatusReader = getattr(
        request.app.state, "index_status_reader", service.NULL_STATUS_READER
    )
    return reader


def get_review_gate(request: Request) -> service.ReviewGate | None:
    # Set by main.py (privacy implementation, spec 023); absent in tests that build their own app.
    gate: service.ReviewGate | None = getattr(request.app.state, "privacy", None)
    return gate


Gate = Annotated[service.ReviewGate | None, Depends(get_review_gate)]


async def _category(
    gate: service.ReviewGate | None, tenant_id: uuid.UUID, category_id: uuid.UUID | None
) -> uuid.UUID | None:
    """FR-PII-22: required once documents wait for a review."""
    if gate is None:
        return None
    if category_id is None and gate.enabled:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "category is required")
    try:
        return await gate.check_category(tenant_id, category_id)
    except service.UnknownCategory as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


StatusReader = Annotated[service.IndexStatusReader, Depends(get_index_status_reader)]
Admin = Annotated[CurrentUser, Depends(require_admin)]
Config = Annotated[Settings, Depends(get_settings)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _forbidden() -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


Access = Annotated[AccessService, Depends(get_access)]
User = Annotated[CurrentUser, Depends(require_user)]


async def _document_access(repo: Repo, user: CurrentUser, document_id: uuid.UUID) -> DocumentAccess:
    try:
        return await service.document_access(repo, user.tenant_id, document_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc


async def require_reader(
    document_id: uuid.UUID, repo: Repo, user: User, access: Access
) -> CurrentUser:
    """BR-ACC-01: a document outside the caller's scope answers 404, as if it did not exist."""
    doc = await _document_access(repo, user, document_id)
    if not await access.can_read_document(user, doc.department_ids, doc.classification):
        raise _not_found()
    return user


async def require_manager(
    document_id: uuid.UUID, repo: Repo, user: User, access: Access
) -> CurrentUser:
    """FR-ACC-19: Super Admin, or Dept Admin of every department of the document."""
    doc = await _document_access(repo, user, document_id)
    if await access.can_manage_document(user, doc.department_ids):
        return user
    if await access.can_read_document(user, doc.department_ids, doc.classification):
        raise _forbidden()
    raise _not_found()


async def require_version_uploader(
    document_id: uuid.UUID, repo: Repo, user: User, access: Access
) -> CurrentUser:
    """FR-ACC-08: a new version needs the same tag permission as a new document."""
    doc = await _document_access(repo, user, document_id)
    try:
        await access.can_tag(user, doc.department_ids, doc.classification)
    except AccessDenied:
        if await access.can_read_document(user, doc.department_ids, doc.classification):
            raise _forbidden() from None
        raise _not_found() from None
    return user


Reader = Annotated[CurrentUser, Depends(require_reader)]
Manager = Annotated[CurrentUser, Depends(require_manager)]
VersionUploader = Annotated[CurrentUser, Depends(require_version_uploader)]


# Multipart framing around the file part; generous so honest uploads at the cap pass.
_MULTIPART_OVERHEAD = 64 * 1024


def limit_request_size(request: Request, settings: Config) -> None:
    """Reject by Content-Length before Starlette spools the body to disk. Bodies without a
    length (chunked) are still capped by validation after spooling (TD-0026)."""
    length = request.headers.get("content-length")
    if (
        length
        and length.isdigit()
        and int(length) > settings.ingest_max_bytes + _MULTIPART_OVERHEAD
    ):
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="file too large")


async def _validated(file: UploadFile, settings: Settings) -> ValidatedUpload:
    try:
        # Hashing up to 50 MB is blocking file I/O: keep it off the event loop.
        return await run_in_threadpool(
            validate_upload, file.filename, file.file, settings.ingest_max_bytes
        )
    except UploadRejectedError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.reason) from exc


@router.post("", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(limit_request_size)])
async def upload_document(
    file: UploadFile,
    repo: Repo,
    store: Store,
    queue: Queue,
    admin: User,
    access: Access,
    settings: Config,
    departments: Annotated[list[uuid.UUID], Form(min_length=1, max_length=20)],
    gate: Gate,
    classification: Annotated[Classification, Form()] = Classification.INTERNAL,
    title: Annotated[str | None, Form(max_length=500)] = None,
    category: Annotated[uuid.UUID | None, Form()] = None,
) -> UploadAccepted:
    try:
        await access.can_tag(admin, departments, classification)  # FR-ACC-08, before any I/O
    except AccessDenied:
        raise _forbidden() from None
    category_id = await _category(gate, admin.tenant_id, category)
    upload = await _validated(file, settings)
    return await service.upload_document(
        repo,
        store,
        queue,
        admin,
        title,
        upload,
        file.file,
        DocumentAccess(
            department_ids=departments, classification=classification, category_id=category_id
        ),
    )


@router.post(
    "/{document_id}/versions",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(limit_request_size)],
    responses={200: {"description": "Same content as the latest version (BR-ING-02)"}},
)
async def upload_version(
    document_id: uuid.UUID,
    file: UploadFile,
    repo: Repo,
    store: Store,
    queue: Queue,
    admin: VersionUploader,
    settings: Config,
    response: Response,
) -> UploadAccepted:
    upload = await _validated(file, settings)
    try:
        result = await service.upload_version(
            repo, store, queue, admin, document_id, upload, file.file
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/encrypt-originals", status_code=status.HTTP_202_ACCEPTED)
async def encrypt_originals(request: Request, admin: Admin, settings: Config) -> dict[str, str]:
    """FR-PII-30: one-off, safe to repeat. Encrypts files stored before PII_DATA_KEYS was set."""
    if settings.pii_data_keys is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "PII_DATA_KEYS is not set")
    try:
        queue = await get_queue(request)
        job = await queue.enqueue_job(service.ENCRYPT_JOB, _job_id=service.ENCRYPT_JOB)
    except (RedisError, OSError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Job queue unavailable") from exc
    return {"status": "queued" if job else "already_running"}


@router.get("")
async def list_documents(
    repo: Repo, admin: User, access: Access, status_reader: StatusReader, gate: Gate
) -> list[DocumentOut]:
    return await service.list_documents(repo, admin, await access.reach(admin), status_reader, gate)


@router.get("/{document_id}")
async def get_document(
    document_id: uuid.UUID, repo: Repo, admin: Reader, status_reader: StatusReader, gate: Gate
) -> DocumentDetail:
    try:
        return await service.get_document(repo, admin, document_id, status_reader, gate)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.get("/{document_id}/versions/{version_id}/parsed")
async def get_parsed(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, store: Store, admin: Reader
) -> ParsedDocument:
    try:
        return await service.get_parsed(repo, store, admin, document_id, version_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.get("/{document_id}/versions/{version_id}/original")
async def download_original(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, store: Store, admin: Manager
) -> StreamingResponse:
    # D-0129: the original is unredacted and may be a quarantined version, so it needs Dept
    # Admin of the document's departments or Super Admin; members read the parsed view.
    try:
        version, stream = await service.open_original(repo, store, admin, document_id, version_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    return StreamingResponse(
        stream,
        # Never let a browser render stored HTML from our origin.
        media_type="application/octet-stream"
        if version.mime_type == "text/html"
        else version.mime_type,
        headers={
            "Content-Length": str(version.size_bytes),
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(version.filename)}",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: uuid.UUID, repo: Repo, admin: Manager, notifier: Notifier, gate: Gate
) -> None:
    try:
        await service.delete_document(repo, admin, document_id, notifier, gate)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.post("/{document_id}/versions/{version_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_version(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, queue: Queue, admin: Manager
) -> UploadAccepted:
    try:
        return await service.retry_version(repo, queue, admin, document_id, version_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/{document_id}/versions/{version_id}/quarantine-decision")
async def quarantine_decision(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    body: QuarantineDecision,
    repo: Repo,
    store: Store,
    admin: Manager,
    notifier: Notifier,
    gate: Gate,
) -> VersionOut:
    try:
        return await service.decide_quarantine(
            repo,
            store,
            admin,
            document_id,
            version_id,
            body.decision == "approve",
            notifier,
            gate,
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/{document_id}/versions/{version_id}/quarantine")
async def quarantine_suspicious_version(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    repo: Repo,
    admin: Manager,
    notifier: Notifier,
) -> VersionOut:
    """FR-INJ-11: quarantine a ready version rated suspicious (same permission as the
    quarantine decision, D-0129)."""
    try:
        return await service.quarantine_suspicious(repo, admin, document_id, version_id, notifier)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/{document_id}/versions/{version_id}/mark-safe")
async def mark_version_safe(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, admin: Manager
) -> VersionOut:
    """FR-RRV-01: clear the suspicious flag (same permission as quarantine, D-0129)."""
    try:
        return await service.mark_safe(repo, admin, document_id, version_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


# The category changes in the review (FR-PII-15), not here.
@router.patch("/{document_id}/access", response_model_exclude={"category_id"})
async def update_document_access(
    document_id: uuid.UUID,
    body: DocumentAccessIn,
    repo: Repo,
    admin: Manager,
    access: Access,
    notifier: Notifier,
) -> DocumentAccess:
    """FR-ACC-15: move a document between departments and/or change its classification."""
    try:
        await access.can_tag(admin, body.department_ids, body.classification)
    except AccessDenied:
        raise _forbidden() from None
    before = await _document_access(repo, admin, document_id)
    try:
        out = await service.update_access(
            repo,
            admin,
            document_id,
            DocumentAccess(department_ids=body.department_ids, classification=body.classification),
            notifier,
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.RetagNotQueued:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "access saved, search index not updated yet; send the same change again",
        ) from None
    if before.classification != out.classification:
        await access.audit_classification_change(admin, document_id, out.classification.value)
    return out


# --- Google Drive connector (FR-ING-13, FR-ING-14, D-0056) ---


def require_gdrive(settings: Config) -> None:
    if not settings.gdrive_enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Drive connector not configured"
        )


# BR-ING-01: Admin-only, like /documents.
connectors_router = APIRouter(
    prefix="/connectors/gdrive",
    tags=["ingestion"],
    dependencies=[Depends(require_admin), Depends(require_gdrive)],
)
# D-0057: public; the one-time OAuth state authenticates the request.
callback_router = APIRouter(prefix="/connectors/gdrive", tags=["ingestion"])


async def get_gdrive_repo(request: Request) -> AsyncIterator[GdriveRepository]:
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlIngestionRepository(session)


class RedisStateStore:
    def __init__(self, request: Request) -> None:
        self._redis = request.app.state.redis

    async def put(self, key: str, value: dict[str, str], ttl_s: int) -> None:
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping=value)
            pipe.expire(key, ttl_s)
            await pipe.execute()

    async def pop(self, key: str) -> dict[str, str] | None:
        # Read and delete in one transaction: a state is usable once.
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.hgetall(key)
            pipe.delete(key)
            data, _ = await pipe.execute()
        if not data:
            return None
        return {
            (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
            for k, v in data.items()
        }


def get_states(request: Request) -> connectors.StateStore:
    return RedisStateStore(request)


def get_oauth(settings: Config) -> OAuthClient:
    return GoogleOAuthClient(settings)


def get_cipher(settings: Config) -> TokenCipher:
    return TokenCipher.from_settings(settings)


def get_drive_factory(settings: Config) -> DriveClientFactory:
    return google_drive_factory(settings)


class ArqSyncEnqueuer:
    def __init__(self, request: Request) -> None:
        self._request = request

    async def enqueue_sync(self, tenant_id: uuid.UUID) -> None:
        queue = await get_queue(self._request)
        await queue.enqueue_job(
            connectors.SYNC_JOB, str(tenant_id), _job_id=connectors.sync_job_id(tenant_id)
        )

    async def enqueue_import(
        self, tenant_id: uuid.UUID, file_ids: list[str], access: DocumentAccess
    ) -> bool:
        queue = await get_queue(self._request)
        job = await queue.enqueue_job(
            connectors.IMPORT_JOB,
            str(tenant_id),
            file_ids,
            access.model_dump(mode="json"),
            _job_id=connectors.import_job_id(tenant_id, file_ids),
        )
        return job is not None


def get_sync_enqueuer(request: Request) -> connectors.SyncEnqueuer:
    return ArqSyncEnqueuer(request)


def get_import_log(request: Request) -> connectors.ImportLog:
    return RedisImportLog(request.app.state.redis)


DriveRepo = Annotated[GdriveRepository, Depends(get_gdrive_repo)]
States = Annotated[connectors.StateStore, Depends(get_states)]
OAuth = Annotated[OAuthClient, Depends(get_oauth)]
Cipher = Annotated[TokenCipher, Depends(get_cipher)]
DriveFactory = Annotated[DriveClientFactory, Depends(get_drive_factory)]
SyncQueue = Annotated[connectors.SyncEnqueuer, Depends(get_sync_enqueuer)]
Imports = Annotated[connectors.ImportLog, Depends(get_import_log)]


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="Drive not connected; reconnect it"
    )


@connectors_router.get("/auth-url")
async def gdrive_auth_url(states: States, oauth: OAuth, admin: Admin) -> GdriveAuthUrl:
    return GdriveAuthUrl(url=await connectors.authorization_url(states, oauth, admin))


@callback_router.get("/callback", dependencies=[Depends(require_gdrive)])
async def gdrive_callback(
    repo: DriveRepo,
    states: States,
    oauth: OAuth,
    cipher: Cipher,
    settings: Config,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    outcome = "error"
    if code and state:
        try:
            await connectors.complete_oauth(repo, states, oauth, cipher, state, code)
            outcome = "connected"
        except Exception as exc:
            # Never echo Google's error or the code back (NFR-ING-04): type name only.
            log.warning("gdrive_oauth_failed", extra={"error": type(exc).__name__})
    target = settings.gdrive_connected_redirect_url
    sep = "&" if "?" in target else "?"
    return RedirectResponse(f"{target}{sep}gdrive={outcome}", status_code=status.HTTP_302_FOUND)


@connectors_router.get("")
async def gdrive_connection(repo: DriveRepo, admin: Admin) -> GdriveConnectionOut:
    try:
        return await connectors.get_connection(repo, admin)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@connectors_router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def gdrive_disconnect(repo: DriveRepo, admin: Admin) -> None:
    try:
        await connectors.disconnect(repo, admin)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@connectors_router.post("/folders", status_code=status.HTTP_201_CREATED)
async def gdrive_add_folder(
    body: GdriveFolderIn,
    repo: DriveRepo,
    cipher: Cipher,
    factory: DriveFactory,
    admin: Admin,
    access: Access,
    gate: Gate,
) -> GdriveFolderOut:
    tags = DocumentAccess(department_ids=body.department_ids, classification=body.classification)
    try:
        await access.can_tag(admin, tags.department_ids, tags.classification)  # FR-ACC-08
        tags.category_id = await _category(gate, admin.tenant_id, body.category_id)
        return await connectors.add_folder(repo, cipher, factory, admin, body.folder_id, tags)
    except AccessDenied:
        raise _forbidden() from None
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except connectors.ConnectorUnavailableError as exc:
        raise _unavailable() from exc


@connectors_router.get("/folders")
async def gdrive_list_folders(repo: DriveRepo, admin: Admin) -> list[GdriveFolderOut]:
    return await connectors.list_folders(repo, admin)


@connectors_router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def gdrive_remove_folder(folder_id: uuid.UUID, repo: DriveRepo, admin: Admin) -> None:
    try:
        await connectors.remove_folder(repo, admin, folder_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@connectors_router.post("/sync", status_code=status.HTTP_202_ACCEPTED)
async def gdrive_sync(repo: DriveRepo, queue: SyncQueue, admin: Admin) -> SyncAccepted:
    try:
        await connectors.request_sync(repo, queue, admin)
    except connectors.ConnectorUnavailableError as exc:
        raise _unavailable() from exc
    return SyncAccepted(queued=True)


@connectors_router.get("/browse")
async def gdrive_browse(
    repo: DriveRepo,
    cipher: Cipher,
    factory: DriveFactory,
    admin: Admin,
    folder_id: str = "root",
) -> list[DriveItemOut]:
    """D-0060: one level of the connected Drive, for the file picker."""
    try:
        return await connectors.browse(repo, cipher, factory, admin, folder_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except connectors.ConnectorUnavailableError as exc:
        raise _unavailable() from exc


@connectors_router.get("/imports")
async def gdrive_imports(imports: Imports, admin: Admin) -> list[GdriveImportOut]:
    """FR-ING-19: how far each picked file got, also when it never became a document."""
    return await connectors.list_imports(imports, admin)


@connectors_router.post("/import", status_code=status.HTTP_202_ACCEPTED)
async def gdrive_import(
    body: GdriveImportIn,
    repo: DriveRepo,
    queue: SyncQueue,
    imports: Imports,
    admin: Admin,
    access: Access,
    gate: Gate,
) -> SyncAccepted:
    """D-0060: queue an import of picked Drive files."""
    tags = DocumentAccess(department_ids=body.department_ids, classification=body.classification)
    try:
        await access.can_tag(admin, tags.department_ids, tags.classification)  # FR-ACC-08
        tags.category_id = await _category(gate, admin.tenant_id, body.category_id)
        await connectors.request_import(repo, queue, imports, admin, body.file_ids, tags)
    except AccessDenied:
        raise _forbidden() from None
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except connectors.ConnectorUnavailableError as exc:
        raise _unavailable() from exc
    return SyncAccepted(queued=True)
