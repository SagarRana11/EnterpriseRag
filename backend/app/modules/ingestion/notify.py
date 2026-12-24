"""Index events for the chunking module (FR-CHK-01/02). Ingestion does not import chunking:
the implementation is injected by the wiring files (`main.py`, `worker.py`), so the module
dependency stays one-way (C-ARCH-1). Public via `ingestion.service`."""

import logging
import uuid
from typing import Protocol

from app.modules.ingestion.schemas import IndexSummary

log = logging.getLogger(__name__)


class IndexNotifier(Protocol):
    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...
    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...
    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...


class NullNotifier:
    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        return None

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        return None

    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        return None


NULL_NOTIFIER = NullNotifier()


async def notify_activated(
    notifier: IndexNotifier, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> None:
    # Sent after commit; a lost event is recovered by the chunking sweep (FR-CHK-11).
    try:
        await notifier.document_activated(tenant_id, document_id)
    except Exception:
        log.warning("index_notify_failed", extra={"document_id": str(document_id)})


async def notify_deleted(
    notifier: IndexNotifier, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> None:
    try:
        await notifier.document_deleted(tenant_id, document_id)
    except Exception:
        log.warning("unindex_notify_failed", extra={"document_id": str(document_id)})


class IndexStatusReader(Protocol):
    """FR-CHK-09, FR-CHK-18: index state of documents, implemented by chunking and injected.
    Documents without a state are left out."""

    async def index_summaries(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, IndexSummary]: ...


class NullStatusReader:
    async def index_summaries(
        self, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, IndexSummary]:
        return {}


NULL_STATUS_READER = NullStatusReader()


async def read_index_summaries(
    reader: IndexStatusReader, tenant_id: uuid.UUID, document_ids: list[uuid.UUID]
) -> dict[uuid.UUID, IndexSummary]:
    # Documents must still load when the index state cannot be read.
    try:
        return await reader.index_summaries(tenant_id, document_ids)
    except Exception:
        log.warning("index_status_unavailable", extra={"documents": len(document_ids)})
        return {}
