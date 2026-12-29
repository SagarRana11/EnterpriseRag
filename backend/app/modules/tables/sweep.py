"""Tables sweep (FR-TSQ-01): documents whose stored tables are missing, outdated or left over.
Free of Arq. The first run after the upgrade stores the tables of every existing document."""

import uuid
from datetime import datetime
from typing import Protocol

from app.modules.ingestion.schemas import ReadyVersionRef
from app.modules.tables.indexer import is_current
from app.modules.tables.repository import SqlTablesRepository
from app.modules.tables.schemas import TableStatus

PAGE = 500


class ReadyLister(Protocol):
    async def list_ready_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int = ...
    ) -> list[ReadyVersionRef]: ...


async def ready_versions(
    reader: ReadyLister, tenant_id: uuid.UUID
) -> dict[uuid.UUID, ReadyVersionRef]:
    out: dict[uuid.UUID, ReadyVersionRef] = {}
    after: tuple[datetime, uuid.UUID] | None = None
    while True:
        page = await reader.list_ready_versions(tenant_id, after, PAGE)
        out.update({ref.document_id: ref for ref in page})
        if len(page) < PAGE:
            return out
        after = (page[-1].changed_at, page[-1].document_id)


async def plan_tables_sweep(
    repo: SqlTablesRepository, reader: ReadyLister, default_tenant: uuid.UUID
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(tenant, document) pairs that need an `index_tables` run."""
    out: list[tuple[uuid.UUID, uuid.UUID]] = []
    for tenant in sorted({default_tenant, *await repo.tenants()}):
        ready = await ready_versions(reader, tenant)
        states = {s.document_id: s for s in await repo.tenant_states(tenant)}
        for doc, ref in ready.items():
            state = states.get(doc)
            if state is None or not is_current(state, ref):
                out.append((tenant, doc))
            elif state.status == TableStatus.PENDING:
                out.append((tenant, doc))  # its retry may have been lost
        out += [(tenant, doc) for doc in states if doc not in ready]
    return out
