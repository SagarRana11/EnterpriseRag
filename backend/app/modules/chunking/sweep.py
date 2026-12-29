"""Chunking sweep (FR-CHK-11): re-enqueue documents whose active version is not indexed,
index work stuck for over 90 min, and chunks of documents that are gone. Free of Arq."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.modules.chunking.indexer import CHUNKER_VERSION, CLEANUP_PENDING
from app.modules.chunking.repository import ChunkingRepository
from app.modules.chunking.schemas import IndexStatus
from app.modules.ingestion.schemas import ReadyVersionRef

STUCK_AFTER = timedelta(minutes=90)  # above INDEX_TIMEOUT_S (D-0147)
PAGE = 500


class ReadyLister(Protocol):
    async def list_ready_versions(
        self, tenant_id: uuid.UUID, after: tuple[datetime, uuid.UUID] | None, limit: int = ...
    ) -> list[ReadyVersionRef]: ...


@dataclass(frozen=True)
class SweepPlan:
    index: list[tuple[uuid.UUID, uuid.UUID]]
    unindex: list[tuple[uuid.UUID, uuid.UUID]]


async def _active(reader: ReadyLister, tenant_id: uuid.UUID) -> dict[uuid.UUID, uuid.UUID]:
    """document_id -> active version_id for all live documents of the tenant."""
    out: dict[uuid.UUID, uuid.UUID] = {}
    after: tuple[datetime, uuid.UUID] | None = None
    while True:
        page = await reader.list_ready_versions(tenant_id, after, PAGE)
        for ref in page:
            out[ref.document_id] = ref.version_id
        if len(page) < PAGE:
            return out
        after = (page[-1].changed_at, page[-1].document_id)


async def plan_sweep(
    repo: ChunkingRepository,
    reader: ReadyLister,
    default_tenant: uuid.UUID,
    now: datetime | None = None,
    chunker_version: int = CHUNKER_VERSION,
) -> SweepPlan:
    now = now or datetime.now(UTC)
    index: list[tuple[uuid.UUID, uuid.UUID]] = []
    unindex: list[tuple[uuid.UUID, uuid.UUID]] = []
    for tenant in sorted({default_tenant, *await repo.tenants()}):
        active = await _active(reader, tenant)
        states = {s.document_id: s for s in await repo.tenant_states(tenant)}
        for doc, version in active.items():
            st = states.get(doc)
            if st is None:
                index.append((tenant, doc))  # missed activation event
                continue
            busy = st.status in (IndexStatus.PENDING, IndexStatus.INDEXING)
            stuck = busy and st.updated_at < now - STUCK_AFTER
            if stuck:
                index.append((tenant, doc))
            elif st.indexed_version_id == version and st.error == CLEANUP_PENDING:
                index.append((tenant, doc))  # re-run old-version cleanup (FR-CHK-06)
            elif (
                st.status == IndexStatus.INDEXED
                and st.indexed_version_id == version
                and st.chunker_version != chunker_version
            ):
                index.append((tenant, doc))  # FR-CK2-10, FR-TSQ-15: made by another chunker
            elif busy or st.indexed_version_id == version:
                continue
            elif st.status == IndexStatus.FAILED and st.target_version_id == version:
                continue  # FR-CHK-08: failed waits for an Admin re-index
            else:
                index.append((tenant, doc))
        unindex += [(tenant, doc) for doc in states if doc not in active]
    return SweepPlan(index=index, unindex=unindex)
