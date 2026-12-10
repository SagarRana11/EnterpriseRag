"""HTTP routes for the ingestion module (FR-ING-03, FR-ING-05). Admin only (BR-ING-01)."""

import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.queue import get_queue
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import get_settings, require_admin
from app.modules.ingestion import connectors, service
from app.modules.ingestion.gdrive import (
    DriveClientFactory,
    GoogleOAuthClient,
    OAuthClient,
    TokenCipher,
    google_drive_factory,
)
from app.modules.ingestion.repository import (
    GdriveRepository,
    IngestionRepository,
    SqlIngestionRepository,
)
from app.modules.ingestion.schemas import (
    DocumentDetail,
    DocumentOut,
    DriveItemOut,
    GdriveAuthUrl,
    GdriveConnectionOut,
    GdriveFolderIn,
    GdriveFolderOut,
    GdriveImportIn,
    ParsedDocument,
    QuarantineDecision,
    SyncAccepted,
    UploadAccepted,
    VersionOut,
)
from app.modules.ingestion.storage import ObjectStore
from app.modules.ingestion.validation import UploadRejectedError, ValidatedUpload, validate_upload

log = logging.getLogger(__name__)

# BR-ING-01: every route is Admin-only.
router = APIRouter(prefix="/documents", tags=["ingestion"], dependencies=[Depends(require_admin)])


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


StatusReader = Annotated[service.IndexStatusReader, Depends(get_index_status_reader)]
Admin = Annotated[CurrentUser, Depends(require_admin)]
Config = Annotated[Settings, Depends(get_settings)]


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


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
    admin: Admin,
    settings: Config,
    title: Annotated[str | None, Form(max_length=500)] = None,
) -> UploadAccepted:
    upload = await _validated(file, settings)
    return await service.upload_document(repo, store, queue, admin, title, upload, file.file)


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
    admin: Admin,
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


@router.get("")
async def list_documents(repo: Repo, admin: Admin) -> list[DocumentOut]:
    return await service.list_documents(repo, admin)


@router.get("/{document_id}")
async def get_document(
    document_id: uuid.UUID, repo: Repo, admin: Admin, status_reader: StatusReader
) -> DocumentDetail:
    try:
        return await service.get_document(repo, admin, document_id, status_reader)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.get("/{document_id}/versions/{version_id}/parsed")
async def get_parsed(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, store: Store, admin: Admin
) -> ParsedDocument:
    try:
        return await service.get_parsed(repo, store, admin, document_id, version_id)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.get("/{document_id}/versions/{version_id}/original")
async def download_original(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, store: Store, admin: Admin
) -> StreamingResponse:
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
    document_id: uuid.UUID, repo: Repo, admin: Admin, notifier: Notifier
) -> None:
    try:
        await service.delete_document(repo, admin, document_id, notifier)
    except service.NotFoundError as exc:
        raise _not_found() from exc


@router.post("/{document_id}/versions/{version_id}/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_version(
    document_id: uuid.UUID, version_id: uuid.UUID, repo: Repo, queue: Queue, admin: Admin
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
    admin: Admin,
    notifier: Notifier,
) -> VersionOut:
    try:
        return await service.decide_quarantine(
            repo, store, admin, document_id, version_id, body.decision == "approve", notifier
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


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

    async def enqueue_import(self, tenant_id: uuid.UUID, file_ids: list[str]) -> None:
        queue = await get_queue(self._request)
        await queue.enqueue_job(
            connectors.IMPORT_JOB,
            str(tenant_id),
            file_ids,
            _job_id=connectors.import_job_id(tenant_id, file_ids),
        )


def get_sync_enqueuer(request: Request) -> connectors.SyncEnqueuer:
    return ArqSyncEnqueuer(request)


DriveRepo = Annotated[GdriveRepository, Depends(get_gdrive_repo)]
States = Annotated[connectors.StateStore, Depends(get_states)]
OAuth = Annotated[OAuthClient, Depends(get_oauth)]
Cipher = Annotated[TokenCipher, Depends(get_cipher)]
DriveFactory = Annotated[DriveClientFactory, Depends(get_drive_factory)]
SyncQueue = Annotated[connectors.SyncEnqueuer, Depends(get_sync_enqueuer)]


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
    body: GdriveFolderIn, repo: DriveRepo, cipher: Cipher, factory: DriveFactory, admin: Admin
) -> GdriveFolderOut:
    try:
        return await connectors.add_folder(repo, cipher, factory, admin, body.folder_id)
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


@connectors_router.post("/import", status_code=status.HTTP_202_ACCEPTED)
async def gdrive_import(
    body: GdriveImportIn, repo: DriveRepo, queue: SyncQueue, admin: Admin
) -> SyncAccepted:
    """D-0060: queue an import of picked Drive files."""
    try:
        await connectors.request_import(repo, queue, admin, body.file_ids)
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except connectors.ConnectorUnavailableError as exc:
        raise _unavailable() from exc
    return SyncAccepted(queued=True)
