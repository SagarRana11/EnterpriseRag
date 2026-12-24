"""Graph sweep (FR-GRF-08): documents whose graph is missing, outdated or left over, and
departments that are off but not cleared yet. Free of Arq."""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.modules.graphrag.indexer import (
    NO_ANSWER,
    NO_CHUNKS,
    same_content,
    same_place,
    targets,
)
from app.modules.graphrag.models import GraphIndexState
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.graphrag.schemas import GraphStatus
from app.modules.ingestion.schemas import ReadyVersionRef

_PAGE = 500
# Wait after a failure: doubles with each attempt, then hourly while the cause may pass.
_RETRY_BASE = timedelta(minutes=1)
_RETRY_FAILED = timedelta(hours=1)
_RETRY_CHUNKS = timedelta(minutes=10)  # the index job normally calls first


class ReadyLister(Protocol):
    async def list_ready_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int = ...
    ) -> list[ReadyVersionRef]: ...


class ChunkTimes(Protocol):
    async def indexed_at(self, tenant_id: uuid.UUID) -> dict[uuid.UUID, datetime]: ...


@dataclass
class GraphSweep:
    documents: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    departments: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)


async def ready_versions(reader: ReadyLister, tenant_id: uuid.UUID) -> list[ReadyVersionRef]:
    out: list[ReadyVersionRef] = []
    after: tuple[datetime, uuid.UUID] | None = None
    while True:
        page = await reader.list_ready_versions(tenant_id, after, _PAGE)
        out += page
        if len(page) < _PAGE:
            return out
        after = (page[-1].changed_at, page[-1].document_id)


def is_due(
    ref: ReadyVersionRef,
    state: GraphIndexState | None,
    depts: list[uuid.UUID],
    chunks_at: datetime | None,
    now: datetime,
) -> bool:
    if state is None:
        return bool(depts)
    if not depts:
        return True  # something is stored that no department wants
    if not same_content(state, ref):
        return True
    age = now - state.updated_at
    if state.status == GraphStatus.INDEXED:
        return not same_place(state, ref, depts) or chunks_at != state.chunks_at
    if state.status == GraphStatus.FAILED:
        # Extraction that gives nothing usable is final until the document changes.
        if state.error == NO_ANSWER:
            return chunks_at != state.chunks_at
        return age > _RETRY_FAILED
    if state.error is None:
        return True
    wait = _RETRY_CHUNKS if state.error == NO_CHUNKS else _RETRY_BASE * 2**state.attempts
    return age > wait


async def plan_graph_sweep(
    repo: SqlGraphRepository,
    reader: ReadyLister,
    chunks: ChunkTimes,
    now: datetime | None = None,
) -> GraphSweep:
    """Documents in work order: started ones first, so they become usable soonest."""
    now = now or datetime.now(UTC)
    plan = GraphSweep()
    for tenant in await repo.tenants():
        rows = await repo.departments(tenant)
        enabled = {r.department_id for r in rows if r.enabled}
        plan.departments += [
            (tenant, r.department_id) for r in rows if not r.enabled and not r.cleared
        ]
        ready = {r.document_id: r for r in await ready_versions(reader, tenant)}
        states = {s.document_id: s for s in await repo.states(tenant)}
        times = await chunks.indexed_at(tenant)
        due = [
            d
            for d, r in ready.items()
            if is_due(r, states.get(d), targets(r, enabled), times.get(d), now)
        ]
        due.sort(key=lambda d: d not in states)
        plan.documents += [(tenant, doc) for doc in states if doc not in ready]
        plan.documents += [(tenant, doc) for doc in due]
    return plan
