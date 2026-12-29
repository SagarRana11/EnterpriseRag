"""Composition shared by `main.py` and `worker.py` (MD-5): who hears about document changes, and
the agent's evidence sources. One place, so an offline evaluation measures what users get."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.ai.llm import LLM
from app.core.config import Settings
from app.modules.access.service import CollectionProvisioner
from app.modules.agent.graph import EvidenceSource
from app.modules.agent.schemas import SourceKind
from app.modules.chunking.service import ArqIndexNotifier, ChunkReader
from app.modules.graphrag.service import ArqGraphNotifier, GraphQueryService
from app.modules.graphrag.store import Neo4jGraphStore
from app.modules.ingestion.service import FanOutNotifier, IngestionReader
from app.modules.tables.service import ArqTablesNotifier, TableQueryService


def document_notifier(get_queue: Callable[[], Awaitable[Any]]) -> FanOutNotifier:
    return FanOutNotifier(
        ArqIndexNotifier(get_queue), ArqTablesNotifier(get_queue), ArqGraphNotifier(get_queue)
    )


class FanOutProvisioner:
    """`access.service.CollectionProvisioner` over every store that keeps data per department,
    so a purge removes all of it (FR-ACC-16, FR-GRF-08)."""

    def __init__(self, *targets: CollectionProvisioner) -> None:
        self._targets = targets

    async def ensure(self, department_id: uuid.UUID) -> None:
        for target in self._targets:
            await target.ensure(department_id)

    async def drop(self, department_id: uuid.UUID) -> None:
        for target in self._targets:
            await target.drop(department_id)


def evidence_sources(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    documents: IngestionReader,
    chunks: ChunkReader,
    graph: Neo4jGraphStore,
    llm: LLM,
) -> dict[SourceKind, EvidenceSource]:
    """`llm` is the agent's main model, already behind redaction for a cloud provider
    (BR-AGT-06): a wrong plan gives a wrong figure, so the fast model is not used."""
    sources: dict[SourceKind, EvidenceSource] = {}
    if settings.table_query_enabled:
        sources[SourceKind.TABLE] = TableQueryService(
            sessions=sessions,
            documents=documents,
            llm=llm,
            candidates=settings.table_candidates,
            max_rows=settings.table_max_rows,
            timeout_ms=settings.table_query_timeout_ms,
        )
    # Always there: which departments use it is decided per question (FR-GRF-01).
    sources[SourceKind.GRAPH] = GraphQueryService(
        sessions=sessions,
        store=graph,
        documents=documents,
        chunks=chunks,
        max_hops=settings.graph_max_hops,
        max_evidence=settings.graph_max_evidence,
        max_relations=settings.graph_max_relations,
        timeout_s=settings.graph_query_timeout_s,
    )
    return sources
