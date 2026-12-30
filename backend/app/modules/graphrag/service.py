"""Public service interface of the graphrag module (NFR-GRF-05). `GraphQueryService.answer` is
the agent's graph evidence source; `GraphAdmin` is the department switch."""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import tracing
from app.core.config import Settings
from app.core.jobs import graph_queue
from app.modules.access.schemas import DepartmentOut, Scope
from app.modules.chunking.schemas import DocumentPassages
from app.modules.graphrag import telemetry
from app.modules.graphrag.indexer import Passages, text_hash
from app.modules.graphrag.query import PassageRef, pick_seeds, question_words, rank_passages
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.graphrag.schemas import DepartmentGraph, GraphStatus, RelationType
from app.modules.graphrag.store import (
    FoundRelation,
    GraphReader,
    Neo4jGraphStore,
    Partition,
)
from app.modules.graphrag.sweep import ReadyLister, ready_versions
from app.modules.retrieval.schemas import Citation, Hit, StageScores

log = logging.getLogger(__name__)

GRAPH_JOB = "index_graph"
GRAPH_BACKFILL_JOB = "graph_backfill"
GRAPH_DEPARTMENT_JOB = "graph_department"
_MAX_LINES = 8


class Queue(Protocol):
    async def enqueue_job(
        self,
        function: str,
        *args: Any,
        _job_id: str | None = None,
        _queue_name: str | None = None,
    ) -> Any: ...


GetQueue = Callable[[], Awaitable[Queue]]


async def queue_document(queue: Queue, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
    # New id each time: with a fixed one Arq drops an event that arrives while the job runs.
    job_id = f"graph:{document_id}:{uuid.uuid4().hex}"
    await queue.enqueue_job(
        GRAPH_JOB,
        str(tenant_id),
        str(document_id),
        _job_id=job_id,
        _queue_name=graph_queue(queue),
    )


async def queue_backfill(queue: Queue) -> None:
    await queue.enqueue_job(
        GRAPH_BACKFILL_JOB,
        _job_id=f"graph-backfill:{uuid.uuid4().hex}",
        _queue_name=graph_queue(queue),
    )


async def queue_department(queue: Queue, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
    job_id = f"graph-dept:{department_id}:{uuid.uuid4().hex}"
    await queue.enqueue_job(
        GRAPH_DEPARTMENT_JOB,
        str(tenant_id),
        str(department_id),
        _job_id=job_id,
        _queue_name=graph_queue(queue),
    )


class ArqGraphNotifier:
    """`ingestion.service.IndexNotifier` for the graph. Activation is not used: the graph needs
    the chunks, so the index job calls `indexed` when they are ready (FR-GRF-03)."""

    def __init__(self, get_queue: GetQueue) -> None:
        self._get_queue = get_queue

    async def indexed(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await queue_document(await self._get_queue(), tenant_id, document_id)

    async def document_activated(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        return None

    async def document_deleted(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await queue_document(await self._get_queue(), tenant_id, document_id)

    async def document_retagged(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None:
        await queue_document(await self._get_queue(), tenant_id, document_id)


class UnknownDepartmentError(LookupError):
    pass


class GraphAdmin:
    """FR-GRF-01, FR-GRF-02. The caller has checked that the user is a Super Admin."""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        documents: ReadyLister,
        get_queue: GetQueue,
    ) -> None:
        self._sessions = sessions
        self._documents = documents
        self._get_queue = get_queue

    async def list(
        self, tenant_id: uuid.UUID, departments: Sequence[DepartmentOut]
    ) -> list[DepartmentGraph]:
        async with self._sessions() as session:
            repo = SqlGraphRepository(session)
            enabled = await repo.enabled(tenant_id)
            states = await repo.states(tenant_id)
        ready = await ready_versions(self._documents, tenant_id)
        status = {s.document_id: s.status for s in states}

        def count(department_id: uuid.UUID, wanted: GraphStatus | None = None) -> int:
            mine = [r for r in ready if department_id in r.department_ids]
            return sum(wanted is None or status.get(r.document_id) == wanted for r in mine)

        return [
            DepartmentGraph(
                department_id=d.id,
                name=d.name,
                enabled=d.id in enabled,
                documents=count(d.id),
                indexed=count(d.id, GraphStatus.INDEXED) if d.id in enabled else 0,
                failed=count(d.id, GraphStatus.FAILED) if d.id in enabled else 0,
            )
            for d in departments
        ]

    async def switch(
        self,
        tenant_id: uuid.UUID,
        department_id: uuid.UUID,
        enabled: bool,
        departments: Sequence[DepartmentOut],
    ) -> DepartmentGraph:
        mine = [d for d in departments if d.id == department_id]
        if not mine:
            raise UnknownDepartmentError(department_id)
        async with self._sessions() as session:
            repo = SqlGraphRepository(session)
            await repo.switch(tenant_id, department_id, enabled)
            await repo.commit()
        await self._queue(tenant_id, department_id)
        log.info("graph_switch", extra={"department_id": str(department_id), "enabled": enabled})
        return (await self.list(tenant_id, mine))[0]

    async def _queue(self, tenant_id: uuid.UUID, department_id: uuid.UUID) -> None:
        try:
            await queue_department(await self._get_queue(), tenant_id, department_id)
        except Exception as exc:  # noqa: BLE001  # the switch is saved; the sweep does the work
            log.warning("graph_queue_failed", extra={"error": type(exc).__name__})

    # `access.service.CollectionProvisioner`: a purged department loses its graph as well.
    async def ensure(self, department_id: uuid.UUID) -> None:
        return None

    async def drop(self, department_id: uuid.UUID) -> None:
        async with self._sessions() as session:
            repo = SqlGraphRepository(session)
            tenant_id = await repo.switch_off_purged(department_id)
            await repo.commit()
        if tenant_id is not None:
            await self._queue(tenant_id, department_id)


class CurrentDocuments(Protocol):
    """`ingestion.service.IngestionReader.is_current`."""

    async def is_current(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID, version_id: uuid.UUID, scope: Scope
    ) -> bool: ...


class GraphQueryService:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        store: GraphReader,
        documents: CurrentDocuments,
        chunks: Passages,
        max_hops: int,
        max_evidence: int,
        max_relations: int,
        timeout_s: float,
    ) -> None:
        self._sessions = sessions
        self._store = store
        self._documents = documents
        self._chunks = chunks
        self._max_hops = max_hops
        self._max_evidence = max_evidence
        self._max_relations = max_relations
        self._timeout_s = timeout_s

    async def _parts(self, tenant_id: uuid.UUID, scope: Scope) -> list[Partition]:
        async with self._sessions() as session:
            enabled = await SqlGraphRepository(session).enabled(tenant_id)
        return [
            Partition(tenant_id, e.department_id, tuple(c.value for c in e.classifications))
            for e in scope.entries
            if e.department_id in enabled
        ]

    async def available(self, tenant_id: uuid.UUID, scope: Scope) -> bool:
        """With the graph off in every department of the caller, the turn runs as before."""
        return bool(await self._parts(tenant_id, scope))

    async def answer(self, tenant_id: uuid.UUID, question: str, scope: Scope) -> list[Hit]:
        """FR-GRF-10. Raises when Neo4j is down or slow; the agent then answers from passages
        (BR-GRF-04)."""
        start = time.perf_counter()
        outcome = "failed"
        try:
            with tracing.step("graph.answer") as span:
                span.record(input=lambda: {"question": question})
                async with asyncio.timeout(self._timeout_s * 2):
                    hits, outcome = await self._answer(tenant_id, question, scope)
                span.record(output=lambda: {"outcome": outcome, "text": [h.text for h in hits]})
            return hits
        finally:
            telemetry.QUESTIONS.labels(outcome).inc()
            telemetry.QUESTION_SECONDS.observe(time.perf_counter() - start)

    async def _answer(
        self, tenant_id: uuid.UUID, question: str, scope: Scope
    ) -> tuple[list[Hit], str]:
        parts = await self._parts(tenant_id, scope)
        if not parts:
            return [], "off"
        budget = max(1, self._max_relations // len(parts))
        walks = await asyncio.gather(*(self._walk(p, question, budget) for p in parts))
        hops: list[list[FoundRelation]] = [[] for _ in range(self._max_hops)]
        titles: list[FoundRelation] = []
        for found, names in walks:
            titles += names
            for n, relations in enumerate(found):
                hops[n] += relations
        ranked = rank_passages(hops)
        if not ranked:
            return [], "no_entity"
        hits = await self._evidence(tenant_id, ranked, titles, scope)
        return hits, "answered" if hits else "no_passage"

    async def _walk(
        self, part: Partition, question: str, budget: int
    ) -> tuple[list[list[FoundRelation]], list[FoundRelation]]:
        """Relations per hop, at most `budget` in all (NFR-GRF-01), and the titles of document
        codes seen on the way."""
        found = await self._store.candidates(part, question_words(question))
        seeds = pick_seeds(question, found)
        if not seeds:
            return [], []
        titles = await self._store.titles(part, seeds)
        # A code and its title are one thing, so this step is not counted as a hop.
        frontier = set(seeds) | {u for r in titles for u in (r.source_uid, r.target_uid)}
        visited: set[str] = set()
        hops = []
        for hop in range(self._max_hops):
            if not frontier:
                break
            # An even share for each hop left: one large document must not use up the second.
            limit = max(1, budget // (self._max_hops - hop))
            # Mentions only next to the question's own entities: one more step through a
            # document would reach everything that document names.
            relations = await self._store.neighbours(
                part, sorted(frontier), sorted(visited), hop == 0, limit
            )
            budget -= len(relations)
            hops.append(relations)
            visited |= frontier
            frontier = {
                u
                for r in relations
                if r.type != RelationType.MENTIONS or hop == 0
                for u in (r.source_uid, r.target_uid)
            } - visited
        ends = {u for h in hops for r in h for u in (r.source_uid, r.target_uid)}
        titles += await self._store.titles(part, sorted(ends))
        return hops, titles

    async def _evidence(
        self,
        tenant_id: uuid.UUID,
        ranked: Sequence[PassageRef],
        titles: Sequence[FoundRelation],
        scope: Scope,
    ) -> list[Hit]:
        documents: dict[uuid.UUID, DocumentPassages | None] = {}
        current: dict[tuple[uuid.UUID, uuid.UUID], bool] = {}

        async def is_current(document_id: uuid.UUID, version_id: uuid.UUID) -> bool:
            """BR-GRF-02: the graph can lag behind a re-tag, a deletion or a new version."""
            at = (document_id, version_id)
            if at not in current:
                current[at] = await self._documents.is_current(tenant_id, *at, scope)
            return current[at]

        hits: list[Hit] = []
        for ref in ranked:
            if len(hits) == self._max_evidence:
                break
            if ref.document_id not in documents:
                documents[ref.document_id] = (
                    await self._chunks.passages(tenant_id, ref.document_id)
                    if await is_current(ref.document_id, ref.version_id)
                    else None
                )
            # A title comes from the document it names, which may be another one than the
            # document of the passage: that one must be readable now as well.
            ends = {u for r in ref.relations for u in (r.source_uid, r.target_uid)}
            names = {
                t.source_uid: t.target
                for t in titles
                if t.source_uid in ends and await is_current(t.document_id, t.version_id)
            }
            hit = _hit(ref, documents[ref.document_id], names)
            if hit is not None:
                hits.append(hit)
        return hits


def _hit(ref: PassageRef, doc: DocumentPassages | None, titles: dict[str, str]) -> Hit | None:
    if doc is None or doc.version_id != ref.version_id:
        return None
    # By text, not by position: chunks may have been made again since (BR-GRF-05).
    passage = next((p for p in doc.passages if text_hash(p.text) == ref.text_hash), None)
    if passage is None:
        return None

    def name(uid: str, value: str) -> str:
        return f"{value} ({titles[uid]})" if uid in titles else value

    lines = [
        f"- {name(r.source_uid, r.source)} {r.type.replace('_', ' ')} "
        f"{name(r.target_uid, r.target)}"
        for r in sorted(ref.relations, key=lambda r: r.type == RelationType.MENTIONS)
    ]
    text = "\n".join(["Connections found in this passage:", *lines[:_MAX_LINES], "", passage.text])
    return Hit(
        text=text,
        own_text=passage.text,  # the names above may come from another document's title
        citation=Citation(
            document_id=ref.document_id,
            department_id=ref.department_id,
            title=doc.title,
            filename=doc.filename,
            version=doc.version,
            section=passage.section,
            page_start=passage.page_start,
            page_end=passage.page_end,
        ),
        scores=StageScores(rrf=1.0),
    )


def open_graph_store(settings: Settings) -> Neo4jGraphStore:
    """For the wiring files. No I/O until first use."""
    return Neo4jGraphStore(settings)
