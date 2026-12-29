"""Persistence of the graphrag module in Postgres. Internal. Every query filters by tenant_id,
except the department purge, whose caller has only the department (ids are unique)."""

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.graphrag.extract import EXTRACTOR_VERSION, Extraction
from app.modules.graphrag.models import GraphDepartment, GraphExtract, GraphIndexState
from app.modules.graphrag.schemas import GraphStatus


class SqlGraphRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def commit(self) -> None:
        await self._s.commit()

    # --- switch -------------------------------------------------------------------------------
    async def departments(self, tenant_id: uuid.UUID) -> list[GraphDepartment]:
        q = select(GraphDepartment).where(GraphDepartment.tenant_id == tenant_id)
        return list(await self._s.scalars(q))

    async def enabled(self, tenant_id: uuid.UUID) -> set[uuid.UUID]:
        q = select(GraphDepartment.department_id).where(
            GraphDepartment.tenant_id == tenant_id, GraphDepartment.enabled
        )
        return set(await self._s.scalars(q))

    async def tenants(self) -> list[uuid.UUID]:
        return list(await self._s.scalars(select(GraphDepartment.tenant_id).distinct()))

    async def switch(self, tenant_id: uuid.UUID, department_id: uuid.UUID, on: bool) -> None:
        values = {"enabled": on, "cleared": False}
        q = insert(GraphDepartment).values(
            department_id=department_id, tenant_id=tenant_id, **values
        )
        await self._s.execute(
            q.on_conflict_do_update(
                index_elements=[GraphDepartment.department_id],
                set_={**values, "updated_at": func.now()},
                where=GraphDepartment.tenant_id == tenant_id,
            )
        )

    async def switch_off_purged(self, department_id: uuid.UUID) -> uuid.UUID | None:
        """Returns the tenant, or None when the department never had a graph."""
        q = (
            update(GraphDepartment)
            .where(GraphDepartment.department_id == department_id)
            .values(enabled=False, cleared=False)
            .returning(GraphDepartment.tenant_id)
        )
        return await self._s.scalar(q)

    async def set_cleared(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        """The department's nodes are gone; documents left with no department lose their state."""
        await self._s.execute(
            update(GraphDepartment)
            .where(
                GraphDepartment.tenant_id == tenant_id,
                GraphDepartment.department_id == department_id,
                GraphDepartment.enabled.is_(False),
            )
            .values(cleared=True)
        )
        mine = GraphIndexState.tenant_id == tenant_id
        await self._s.execute(
            update(GraphIndexState)
            .where(mine, GraphIndexState.department_ids.contains([department_id]))
            .values(department_ids=func.array_remove(GraphIndexState.department_ids, department_id))
        )
        await self._s.execute(
            delete(GraphIndexState).where(
                mine, func.cardinality(GraphIndexState.department_ids) == 0
            )
        )

    async def set_pending(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        """The department's nodes may be gone; if it is turned on, its documents are due."""
        await self._s.execute(
            update(GraphIndexState)
            .where(
                GraphIndexState.tenant_id == tenant_id,
                GraphIndexState.department_ids.contains([department_id]),
            )
            .values(status=GraphStatus.PENDING.value, error=None)
        )

    async def set_uncleared(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        await self._s.execute(
            update(GraphDepartment)
            .where(
                GraphDepartment.tenant_id == tenant_id,
                GraphDepartment.department_id == department_id,
            )
            .values(cleared=False)
        )

    # --- extraction ---------------------------------------------------------------------------
    async def extracts(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> dict[str, tuple[Extraction, bool]]:
        """text hash -> (result, failed), of the current extractor only."""
        q = select(GraphExtract).where(
            GraphExtract.tenant_id == tenant_id,
            GraphExtract.document_id == document_id,
            GraphExtract.extractor_version == EXTRACTOR_VERSION,
        )
        return {
            x.text_hash: (Extraction.model_validate(x.data), x.failed)
            for x in await self._s.scalars(q)
        }

    async def save_extract(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        text_hash: str,
        found: Extraction,
        failed: bool,
    ) -> None:
        values = {
            "extractor_version": EXTRACTOR_VERSION,
            "data": found.model_dump(mode="json"),
            "failed": failed,
        }
        q = insert(GraphExtract).values(
            document_id=document_id, text_hash=text_hash, tenant_id=tenant_id, **values
        )
        await self._s.execute(
            q.on_conflict_do_update(index_elements=["document_id", "text_hash"], set_=values)
        )

    async def drop_extracts(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, keep: Collection[str] = ()
    ) -> None:
        q = delete(GraphExtract).where(
            GraphExtract.tenant_id == tenant_id, GraphExtract.document_id == document_id
        )
        if keep:
            q = q.where(GraphExtract.text_hash.notin_(keep))
        await self._s.execute(q)

    # --- state --------------------------------------------------------------------------------
    async def state(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> GraphIndexState | None:
        return await self._s.scalar(
            select(GraphIndexState).where(
                GraphIndexState.tenant_id == tenant_id, GraphIndexState.document_id == document_id
            )
        )

    async def states(self, tenant_id: uuid.UUID) -> list[GraphIndexState]:
        q = select(GraphIndexState).where(GraphIndexState.tenant_id == tenant_id)
        return list(await self._s.scalars(q))

    async def save_state(self, state: GraphIndexState) -> None:
        state.updated_at = func.now()  # also when nothing else changed
        await self._s.merge(state)

    async def rollback(self) -> None:
        await self._s.rollback()

    async def set_chunks_at(self, document_id: uuid.UUID, at: datetime | None) -> None:
        await self._s.execute(
            update(GraphIndexState)
            .where(GraphIndexState.document_id == document_id)
            .values(chunks_at=at)
        )

    async def drop_state(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await self._s.execute(
            delete(GraphIndexState).where(
                GraphIndexState.tenant_id == tenant_id, GraphIndexState.document_id == document_id
            )
        )
