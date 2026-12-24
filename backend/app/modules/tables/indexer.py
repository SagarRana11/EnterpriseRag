"""Store one document's tables (FR-TSQ-01). Free of Arq. Logs carry ids and counts only."""

import asyncio
import logging
import uuid
from dataclasses import dataclass
from typing import Protocol

from app.core.jobs import RetryLater, backoff_s
from app.modules.ingestion.schemas import ActiveParsed, ReadyVersionRef
from app.modules.tables.extract import EXTRACTOR_VERSION, extract_tables
from app.modules.tables.models import TableIndexState
from app.modules.tables.repository import SqlTablesRepository
from app.modules.tables.schemas import TableStatus

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BACKOFF_BASE_S = 10.0
PARSED_UNAVAILABLE = "parsed output unavailable"
STORE_FAILED = "storing tables failed"


class ParsedReader(Protocol):
    """The part of `ingestion.service.IngestionReader` the indexer uses."""

    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None: ...
    async def get_active_parsed(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ActiveParsed | None: ...


@dataclass
class TableIndexDeps:
    repo: SqlTablesRepository
    reader: ParsedReader
    max_rows: int


def _same_content(state: TableIndexState, ref: ReadyVersionRef) -> bool:
    return state.version_id == ref.version_id and state.extractor_version == EXTRACTOR_VERSION


def is_current(state: TableIndexState, ref: ReadyVersionRef) -> bool:
    """Same version, same extraction, same place (a re-tag changes only the place)."""
    return (
        _same_content(state, ref)
        and set(state.department_ids) == set(ref.department_ids)
        and state.classification == ref.classification.value
    )


async def index_tables(deps: TableIndexDeps, tenant_id: uuid.UUID, document_id: uuid.UUID) -> str:
    """Activation, re-tag and deletion all run this: it makes the stored tables match the
    document as it is now."""
    ref = await deps.reader.get_active_version(tenant_id, document_id)
    if ref is None:
        await deps.repo.remove(tenant_id, document_id)
        await deps.repo.commit()
        return "removed"
    state = await deps.repo.state(tenant_id, document_id)
    if state is not None and state.status == TableStatus.INDEXED and is_current(state, ref):
        return "current"
    if state is not None and state.status == TableStatus.INDEXED and _same_content(state, ref):
        # A re-tag keeps the table ids, so a question being answered still finds its table.
        await deps.repo.set_access(
            tenant_id, document_id, ref.department_ids, ref.classification.value
        )
        await deps.repo.save_state(
            _state(
                tenant_id,
                ref,
                TableStatus.INDEXED,
                table_count=state.table_count,
                skipped_count=state.skipped_count,
            )
        )
        await deps.repo.commit()
        return "retagged"
    same_target = state is not None and state.version_id == ref.version_id
    attempts = state.attempts if state is not None and same_target else 0
    try:
        parsed = await deps.reader.get_active_parsed(tenant_id, document_id)
        if parsed is None or parsed.version_id != ref.version_id:
            return await _failed(deps, tenant_id, ref, attempts, PARSED_UNAVAILABLE)
        found = await asyncio.to_thread(extract_tables, parsed.parsed, deps.max_rows)
        await deps.repo.replace(
            tenant_id,
            document_id,
            parsed.version_id,
            parsed.version,
            parsed.title,
            parsed.filename,
            parsed.department_ids,
            parsed.classification.value,
            found.tables,
        )
        await deps.repo.save_state(
            _state(
                tenant_id,
                # The tags actually written: a change made since is seen as outdated.
                ref.model_copy(
                    update={
                        "department_ids": parsed.department_ids,
                        "classification": parsed.classification,
                    }
                ),
                TableStatus.INDEXED,
                table_count=len(found.tables),
                skipped_count=found.skipped,
            )
        )
        await deps.repo.commit()
    except RetryLater:
        raise
    except Exception as exc:  # noqa: BLE001  # any store error: retry, then a safe message
        log.warning(
            "tables_index_error",
            extra={"document_id": str(document_id), "error": type(exc).__name__},
        )
        await deps.repo.rollback()
        return await _failed(deps, tenant_id, ref, attempts, STORE_FAILED)
    log.info(
        "tables_indexed",
        extra={
            "document_id": str(document_id),
            "table_count": len(found.tables),
            "skipped_count": found.skipped,
        },
    )
    return "indexed"


async def _failed(
    deps: TableIndexDeps, tenant_id: uuid.UUID, ref: ReadyVersionRef, attempts: int, message: str
) -> str:
    """Tables of the older version stay stored, but queries skip them (BR-TSQ-01)."""
    attempts += 1
    final = attempts >= MAX_ATTEMPTS
    status = TableStatus.FAILED if final else TableStatus.PENDING
    await deps.repo.save_state(_state(tenant_id, ref, status, attempts=attempts, error=message))
    await deps.repo.commit()
    if final:
        return "failed"
    raise RetryLater(backoff_s(attempts, BACKOFF_BASE_S))


def _state(
    tenant_id: uuid.UUID,
    ref: ReadyVersionRef,
    status: TableStatus,
    table_count: int = 0,
    skipped_count: int = 0,
    attempts: int = 0,
    error: str | None = None,
) -> TableIndexState:
    return TableIndexState(
        document_id=ref.document_id,
        tenant_id=tenant_id,
        version_id=ref.version_id,
        extractor_version=EXTRACTOR_VERSION,
        department_ids=ref.department_ids,
        classification=ref.classification.value,
        status=status.value,
        table_count=table_count,
        skipped_count=skipped_count,
        attempts=attempts,
        error=error,
    )
