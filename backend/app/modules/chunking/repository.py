"""Persistence for the chunking module. Internal: other modules use chunking.service.
Every query filters by tenant_id (NFR-CHK-01)."""

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chunking.models import ChunkIndexState
from app.modules.chunking.schemas import IndexStatus


class ChunkingRepository(Protocol):
    async def state(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ChunkIndexState | None: ...
    async def state_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ChunkIndexState | None: ...
    async def states(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> list[ChunkIndexState]: ...
    async def add(self, state: ChunkIndexState) -> None: ...
    async def remove(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...
    async def stuck(self, before: datetime) -> list[ChunkIndexState]: ...
    async def tenant_states(self, tenant_id: uuid.UUID) -> list[ChunkIndexState]: ...
    async def tenants(self) -> list[uuid.UUID]: ...
    async def commit(self) -> None: ...


class SqlChunkingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def indexed_at(self, tenant_id: uuid.UUID) -> dict[uuid.UUID, datetime]:
        rows = await self._s.execute(
            select(ChunkIndexState.document_id, ChunkIndexState.updated_at).where(
                ChunkIndexState.tenant_id == tenant_id,
                ChunkIndexState.indexed_version_id.is_not(None),
            )
        )
        return {document_id: at for document_id, at in rows}

    async def state(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> ChunkIndexState | None:
        return await self._s.scalar(
            select(ChunkIndexState).where(
                ChunkIndexState.tenant_id == tenant_id,
                ChunkIndexState.document_id == document_id,
            )
        )

    async def state_for_update(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ChunkIndexState | None:
        return await self._s.scalar(
            select(ChunkIndexState)
            .where(
                ChunkIndexState.tenant_id == tenant_id,
                ChunkIndexState.document_id == document_id,
            )
            .with_for_update()
        )

    async def states(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> list[ChunkIndexState]:
        if not document_ids:
            return []
        rows = await self._s.scalars(
            select(ChunkIndexState).where(
                ChunkIndexState.tenant_id == tenant_id,
                ChunkIndexState.document_id.in_(document_ids),
            )
        )
        return list(rows)

    async def add(self, state: ChunkIndexState) -> None:
        self._s.add(state)
        await self._s.flush()

    async def remove(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._s.execute(
            delete(ChunkIndexState).where(
                ChunkIndexState.tenant_id == tenant_id,
                ChunkIndexState.document_id == document_id,
            )
        )

    async def stuck(self, before: datetime) -> list[ChunkIndexState]:
        """All tenants: `pending`/`indexing` not updated since `before` (FR-CHK-11 sweep)."""
        rows = await self._s.scalars(
            select(ChunkIndexState).where(
                ChunkIndexState.status.in_([IndexStatus.PENDING, IndexStatus.INDEXING]),
                ChunkIndexState.updated_at < before,
            )
        )
        return list(rows)

    async def commit(self) -> None:
        await self._s.commit()

    async def tenant_states(self, tenant_id: uuid.UUID) -> list[ChunkIndexState]:
        rows = await self._s.scalars(
            select(ChunkIndexState).where(ChunkIndexState.tenant_id == tenant_id)
        )
        return list(rows)

    async def tenants(self) -> list[uuid.UUID]:
        rows = await self._s.scalars(select(ChunkIndexState.tenant_id).distinct())
        return list(rows)
