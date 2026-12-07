"""HTTP routes for the ingestion module (FR-ING-03, FR-ING-05). Admin only (BR-ING-01)."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.queue import get_queue
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import get_settings, require_admin
from app.modules.ingestion import service
from app.modules.ingestion.repository import IngestionRepository, SqlIngestionRepository
from app.modules.ingestion.schemas import (
    DocumentDetail,
    DocumentOut,
    QuarantineDecision,
    UploadAccepted,
    VersionOut,
)
from app.modules.ingestion.storage import ObjectStore
from app.modules.ingestion.validation import UploadRejectedError, ValidatedUpload, validate_upload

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


Repo = Annotated[IngestionRepository, Depends(get_repo)]
Store = Annotated[ObjectStore, Depends(get_store)]
Queue = Annotated[service.Enqueuer, Depends(get_enqueuer)]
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
async def get_document(document_id: uuid.UUID, repo: Repo, admin: Admin) -> DocumentDetail:
    try:
        return await service.get_document(repo, admin, document_id)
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
async def delete_document(document_id: uuid.UUID, repo: Repo, admin: Admin) -> None:
    try:
        await service.delete_document(repo, admin, document_id)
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
) -> VersionOut:
    try:
        return await service.decide_quarantine(
            repo, store, admin, document_id, version_id, body.decision == "approve"
        )
    except service.NotFoundError as exc:
        raise _not_found() from exc
    except service.ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
