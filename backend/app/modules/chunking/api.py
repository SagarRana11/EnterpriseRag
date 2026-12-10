"""Chunking routes (FR-CHK-10). Admin only (BR-CHK-04)."""

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.queue import queue_from_state
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_admin
from app.modules.chunking import service
from app.modules.chunking.repository import ChunkingRepository, SqlChunkingRepository
from app.modules.ingestion.service import IngestionReader

router = APIRouter(prefix="/documents", tags=["chunking"], dependencies=[Depends(require_admin)])


async def get_repo(request: Request) -> AsyncIterator[ChunkingRepository]:
    async with AsyncSession(request.app.state.db_engine, expire_on_commit=False) as session:
        yield SqlChunkingRepository(session)


def get_lookup(request: Request) -> service.DocumentLookup:
    return IngestionReader(request.app.state.db_engine, request.app.state.settings)


def get_notifier(request: Request) -> service.ArqIndexNotifier:
    return service.ArqIndexNotifier(lambda: queue_from_state(request.app.state))


@router.post("/{document_id}/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex(
    document_id: uuid.UUID,
    repo: Annotated[ChunkingRepository, Depends(get_repo)],
    lookup: Annotated[service.DocumentLookup, Depends(get_lookup)],
    notifier: Annotated[service.ArqIndexNotifier, Depends(get_notifier)],
    admin: Annotated[CurrentUser, Depends(require_admin)],
) -> dict[str, str]:
    try:
        await service.reindex(repo, lookup, notifier, admin.tenant_id, document_id)
    except service.DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found") from exc
    except service.NoActiveVersionError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Document has no active version") from exc
    return {"status": "pending"}
