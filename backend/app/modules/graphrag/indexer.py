"""Build one document's graph (FR-GRF-03, FR-GRF-06, FR-GRF-08). Free of Arq. Each LLM result is
committed as it arrives, so a stopped run continues where it was. Logs carry ids and counts."""

import hashlib
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from app.core import tracing
from app.core.ai.llm import LLM, ChatMessage, LLMBadOutput, LLMUnavailable
from app.modules.chunking.schemas import DocumentPassages, PassageText
from app.modules.chunking.service import ChunksUnavailable
from app.modules.graphrag import telemetry
from app.modules.graphrag.extract import (
    EXTRACT_SYSTEM,
    EXTRACTOR_VERSION,
    Edge,
    Extraction,
    RawExtraction,
    chunk_edges,
    clean_extraction,
    document_name,
    title_edge,
)
from app.modules.graphrag.models import GraphIndexState
from app.modules.graphrag.repository import SqlGraphRepository
from app.modules.graphrag.schemas import GraphStatus
from app.modules.graphrag.store import GraphUnavailable
from app.modules.ingestion.schemas import ReadyVersionRef

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
_EXTRACT_TOKENS = 900
# A batch this size or larger with no usable answer points at the model, not at the chunks.
_ALL_BAD_MIN = 3
NO_ANSWER = "extraction model gives no usable answer"
NO_CHUNKS = "waiting for chunks"


class ActiveVersions(Protocol):
    async def get_active_version(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> ReadyVersionRef | None: ...


class Passages(Protocol):
    async def passages(
        self, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> DocumentPassages | None: ...


class GraphWriter(Protocol):
    async def write_document(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version_id: uuid.UUID,
        department_ids: Sequence[uuid.UUID],
        classification: str,
        edges: Sequence[Edge],
    ) -> None: ...
    async def delete_document(self, tenant_id: uuid.UUID, document_id: uuid.UUID) -> None: ...


@dataclass
class GraphDeps:
    repo: SqlGraphRepository
    documents: ActiveVersions
    chunks: Passages
    store: GraphWriter
    llm: LLM
    batch_chunks: int
    max_chunks: int


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def targets(ref: ReadyVersionRef, enabled: set[uuid.UUID]) -> list[uuid.UUID]:
    return sorted(enabled & set(ref.department_ids))


def same_place(state: GraphIndexState, ref: ReadyVersionRef, depts: list[uuid.UUID]) -> bool:
    return (
        set(state.department_ids) == set(depts) and state.classification == ref.classification.value
    )


def same_content(state: GraphIndexState, ref: ReadyVersionRef) -> bool:
    return state.version_id == ref.version_id and state.extractor_version == EXTRACTOR_VERSION


async def index_graph(
    deps: GraphDeps, tenant_id: uuid.UUID, document_id: uuid.UUID, extract: bool = True
) -> str:
    """Makes the graph match the document as it is now. "more": one batch is done, or, with
    `extract` off, LLM work is needed; the backfill continues it. Failures are kept in the
    state and tried again by the sweep."""
    ref = await deps.documents.get_active_version(tenant_id, document_id)
    state = await deps.repo.state(tenant_id, document_id)
    depts = targets(ref, await deps.repo.enabled(tenant_id)) if ref else []
    if ref is None or not depts:
        return await _remove(deps, tenant_id, document_id, state, deleted=ref is None)
    run = _Run(deps, tenant_id, ref, depts, extract)
    if state is not None:
        run.written = list(state.department_ids)
        run.classification = state.classification
        run.attempts = state.attempts if same_content(state, ref) else 0
    try:
        found = await deps.chunks.passages(tenant_id, document_id)
        if found is None or found.version_id != ref.version_id:
            await run.save(GraphStatus.PENDING, NO_CHUNKS)
            return "waiting"  # the index job calls again when the chunks are there
        run.passages_hash, run.chunks_at = _fingerprint(found), found.indexed_at
        if (
            state is not None
            and state.status == GraphStatus.INDEXED
            and same_content(state, ref)
            and same_place(state, ref, depts)
            and state.passages_hash == run.passages_hash
        ):
            if state.chunks_at != run.chunks_at:
                await deps.repo.set_chunks_at(document_id, run.chunks_at)
                await deps.repo.commit()
            return "current"
        return await run.go(found)
    except LLMUnavailable:
        return await run.fail("extraction model unavailable")
    except GraphUnavailable:
        return await run.fail("graph database unavailable")
    except ChunksUnavailable:
        return await run.fail("chunks unavailable")
    except Exception as exc:  # noqa: BLE001  # one document must not stop the others
        log.warning(
            "graph_index_crash",
            extra={"document_id": str(document_id), "error": type(exc).__name__},
        )
        await deps.repo.rollback()
        return await run.fail("graph indexing failed")


def _fingerprint(found: DocumentPassages) -> str:
    return text_hash("".join(text_hash(p.text) for p in found.passages))


async def _remove(
    deps: GraphDeps,
    tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    state: GraphIndexState | None,
    deleted: bool,
) -> str:
    """The cache stays while the document exists: a department turned on again, or a move back,
    then costs no LLM call."""
    if deleted:
        await deps.repo.drop_extracts(tenant_id, document_id)
        await deps.repo.commit()
    if state is None:
        return "off"
    try:
        await deps.store.delete_document(tenant_id, document_id)
    except GraphUnavailable:
        return "stuck"  # the state stays, so the sweep comes back
    await deps.repo.drop_state(tenant_id, document_id)
    await deps.repo.commit()
    return "removed"


@dataclass
class _Run:
    deps: GraphDeps
    tenant_id: uuid.UUID
    ref: ReadyVersionRef
    depts: list[uuid.UUID]
    extract: bool
    written: list[uuid.UUID] = field(default_factory=list)
    classification: str = ""
    passages_hash: str = ""
    chunks_at: datetime | None = None
    attempts: int = 0
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0

    async def go(self, found: DocumentPassages) -> str:
        repo, doc = self.deps.repo, self.ref.document_id
        passages = found.passages[: self.deps.max_chunks]
        hashes = {text_hash(p.text): p for p in passages}
        cache = await repo.extracts(self.tenant_id, doc)
        todo = [(h, p) for h, p in hashes.items() if h not in cache]
        self.total, self.skipped = len(hashes), len(found.passages) - len(passages)
        self.done = len(hashes) - len(todo)
        if todo and not self.extract:
            self.attempts = 0
            await self.save(GraphStatus.PENDING)
            return "more"
        bad: list[str] = []
        batch = todo[: self.deps.batch_chunks]
        for h, passage in batch:
            with tracing.step(
                "graph.extract",
                session_id=str(doc),
                input={"document": found.title, "section": passage.section, "text": passage.text},
            ) as span:
                result = await self._extract(found.title, passage)
                span.record(
                    output=lambda r=result: (  # type: ignore[misc]
                        r.model_dump(mode="json") if r else {"error": "bad_output"}
                    )
                )
            if result is None:
                bad.append(h)
                continue
            await repo.save_extract(self.tenant_id, doc, h, result, failed=False)
            await repo.commit()
        if len(bad) >= _ALL_BAD_MIN and len(bad) == len(batch):
            if self.attempts + 1 >= MAX_ATTEMPTS and self.written:
                # Final, so nothing would move older relations after a re-tag any more.
                await self.deps.store.delete_document(self.tenant_id, doc)
                self.written = []
            return await self.fail(NO_ANSWER)
        for h in bad:
            await repo.save_extract(self.tenant_id, doc, h, Extraction(), failed=True)
        self.done += len(batch)
        if len(todo) > len(batch):
            self.attempts = 0
            await self.save(GraphStatus.PENDING)
            return "more"
        return await self._project(found, hashes)

    async def _extract(self, title: str, passage: PassageText) -> Extraction | None:
        place = " > ".join([title, *passage.section])
        messages = [
            ChatMessage("system", EXTRACT_SYSTEM),
            ChatMessage("user", f"Document: {place}\n\nPassage:\n{passage.text}"),
        ]
        start = time.perf_counter()
        try:
            raw = await self.deps.llm.complete_json(
                messages, RawExtraction, max_tokens=_EXTRACT_TOKENS
            )
        except LLMBadOutput:
            telemetry.CHUNKS.labels("bad_output").inc()
            return None
        telemetry.CHUNKS.labels("extracted").inc()
        telemetry.CHUNK_SECONDS.observe(time.perf_counter() - start)
        return clean_extraction(raw, passage.text)

    async def _project(self, found: DocumentPassages, hashes: dict[str, PassageText]) -> str:
        repo, doc = self.deps.repo, self.ref.document_id
        # Extraction can take many minutes: write only if nothing moved meanwhile.
        ref = await self.deps.documents.get_active_version(self.tenant_id, doc)
        enabled = await repo.enabled(self.tenant_id)
        if ref is None or ref.version_id != self.ref.version_id:
            await repo.commit()
            return "more"
        self.ref, self.depts = ref, targets(ref, enabled)
        if not self.depts:
            await repo.commit()
            return "more"
        cache = await repo.extracts(self.tenant_id, doc)
        name = document_name(found.title, found.filename)
        edges = [e for e in [title_edge(name)] if e is not None]
        for h, p in hashes.items():
            edges += chunk_edges(name, p.index, p.text, h, cache[h][0])
        # Saved before Neo4j is written: a worker that stops in between leaves a state, and
        # without one a later deletion would not know that there is something to remove.
        self.written = sorted({*self.written, *self.depts})
        await self.save(GraphStatus.PENDING)
        await self.deps.store.write_document(
            self.tenant_id, doc, ref.version_id, self.depts, ref.classification.value, edges
        )
        self.written, self.classification = self.depts, ref.classification.value
        self.failed = sum(cache[h][1] for h in hashes)
        self.attempts = 0
        await repo.drop_extracts(self.tenant_id, doc, keep=hashes)
        await self.save(GraphStatus.INDEXED)
        log.info(
            "graph_indexed",
            extra={
                "document_id": str(doc),
                "chunk_count": self.total,
                "failed_chunks": self.failed,
                "skipped_chunks": self.skipped,
                "relation_count": len(edges),
            },
        )
        return "indexed"

    async def fail(self, message: str) -> str:
        self.attempts += 1
        final = self.attempts >= MAX_ATTEMPTS
        log.warning(
            "graph_index_error", extra={"document_id": str(self.ref.document_id), "error": message}
        )
        await self.save(GraphStatus.FAILED if final else GraphStatus.PENDING, message)
        return "failed" if final else "retry"

    async def save(self, status: GraphStatus, error: str | None = None) -> None:
        await self.deps.repo.save_state(
            GraphIndexState(
                document_id=self.ref.document_id,
                tenant_id=self.tenant_id,
                version_id=self.ref.version_id,
                extractor_version=EXTRACTOR_VERSION,
                department_ids=self.written,
                classification=self.classification or self.ref.classification.value,
                passages_hash=self.passages_hash,
                chunks_at=self.chunks_at,
                status=status.value,
                chunks_total=self.total,
                chunks_done=self.done,
                chunks_failed=self.failed,
                chunks_skipped=self.skipped,
                attempts=self.attempts,
                error=error,
            )
        )
        await self.deps.repo.commit()
