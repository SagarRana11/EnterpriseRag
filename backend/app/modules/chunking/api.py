"""Chunking routes (FR-CHK-10, FR-CHK-16). Admin only (BR-CHK-04)."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.queue import get_queue
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin
from app.modules.chunking import service
from app.modules.chunking.repository import ChunkingRepository, SqlChunkingRepository
from app.modules.chunking.schemas import ChunkList
from app.modules.chunking.vectorstore import VectorStore, VectorStoreUnavailable
from app.modules.ingestion.service import IngestionReader

router = APIRouter(prefix="/documents", tags=["chunking"], dependencies=[Depends(require_admin)])


async def get_repo(request: Request) -> AsyncIterator[ChunkingRepository]:
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlChunkingRepository(session)


def get_lookup(request: Request) -> service.DocumentLookup:
    return IngestionReader(request.app.state.db_engine, request.app.state.settings)


def get_notifier(request: Request) -> service.ReindexNotifier:
    notifier: service.ReindexNotifier = request.app.state.index_notifier  # set by main.py
    return notifier


def get_store(request: Request) -> VectorStore:
    store: VectorStore = request.app.state.chunk_store  # set by main.py
    return store


@router.post("/migrate-legacy-chunks", status_code=status.HTTP_202_ACCEPTED)
async def migrate_legacy_chunks(request: Request) -> dict[str, str]:
    """FR-ACC-17: one-off, safe to repeat. Copies chunks indexed before departments existed
    to each document's current departments (Super Admin only, as the whole router)."""
    try:
        queued = await service.request_legacy_migration(await get_queue(request))
    except (RedisError, OSError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Job queue unavailable") from exc
    return {"status": "queued" if queued else "already_running"}


@router.get("/{document_id}/chunks")
async def list_chunks(
    document_id: uuid.UUID,
    repo: Annotated[ChunkingRepository, Depends(get_repo)],
    store: Annotated[VectorStore, Depends(get_store)],
    lookup: Annotated[service.DocumentLookup, Depends(get_lookup)],
    admin: Annotated[CurrentUser, Depends(require_admin)],
) -> ChunkList:
    try:
        return await service.indexed_chunks(repo, store, lookup, admin.tenant_id, document_id)
    except service.DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found") from exc
    except VectorStoreUnavailable as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Vector store unavailable"
        ) from exc


@router.post("/{document_id}/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex(
    document_id: uuid.UUID,
    repo: Annotated[ChunkingRepository, Depends(get_repo)],
    lookup: Annotated[service.DocumentLookup, Depends(get_lookup)],
    notifier: Annotated[service.ReindexNotifier, Depends(get_notifier)],
    admin: Annotated[CurrentUser, Depends(require_admin)],
) -> dict[str, str]:
    try:
        await service.reindex(repo, lookup, notifier, admin.tenant_id, document_id)
    except service.DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found") from exc
    except service.NoActiveVersionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Document has no active version") from exc
    except (RedisError, OSError) as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Job queue unavailable") from exc
    return {"status": "pending"}
