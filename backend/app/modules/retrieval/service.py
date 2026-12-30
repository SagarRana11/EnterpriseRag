"""Public service interface of the retrieval module (spec 005). Other modules import only this
file and `schemas`. Pipeline: encode -> hybrid (RRF) -> rerank -> MMR, each stage degrading on
its own (FR-RET-08). Logs carry ids and stage names only, never query or chunk text (NFR-RET-04)."""

import asyncio
import logging
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.core import tracing
from app.core.ai.embedding import Embedder
from app.core.ai.rerank import Reranker, RerankUnavailable
from app.core.ai.sparse import SparseEncoder, SparseVector
from app.core.guardrails.kept import KeptValues, Reviewed, current, identify_others
from app.core.guardrails.pii import TextRedactor
from app.modules.access.schemas import ScopeEntry
from app.modules.retrieval import telemetry
from app.modules.retrieval.mmr import mmr
from app.modules.retrieval.schemas import (
    Citation,
    Hit,
    IndexHit,
    SearchFilters,
    SearchResult,
    Stage,
    StageScores,
)

logger = logging.getLogger(__name__)

SAFE_SEARCH_ERROR = "search unavailable"


class SearchUnavailable(RuntimeError):
    def __init__(self) -> None:
        super().__init__(SAFE_SEARCH_ERROR)


class IndexSearch(Protocol):
    """Port owned by retrieval (MD-4), implemented by chunking, which owns the collection
    (D-0079). Searches one department's collection, only the classifications in `department`
    (FR-ACC-11). Must always filter by `tenant_id` (BR-RET-01). With both vectors it fuses by
    RRF (ADR-0008); with one it searches that vector only. Raises `SearchUnavailable`."""

    async def hybrid(
        self,
        tenant_id: uuid.UUID,
        department: ScopeEntry,
        dense: list[float] | None,
        sparse: SparseVector | None,
        filters: SearchFilters,
        prefetch: int,
        limit: int,
    ) -> list[IndexHit]: ...


@dataclass(frozen=True)
class SearchParams:
    prefetch: int
    candidates: int
    final_k: int
    mmr_lambda: float


def _normalise(scores: list[float]) -> list[float]:
    lo, hi = min(scores), max(scores)
    return [1.0 if hi == lo else (s - lo) / (hi - lo) for s in scores]


class SearchService:
    def __init__(
        self,
        embedder: Embedder,
        sparse: SparseEncoder,
        index: IndexSearch,
        reranker: Reranker,
        redactor: TextRedactor,
        params: SearchParams,
        reviewed: Reviewed | None = None,
    ) -> None:
        self._embedder = embedder
        self._sparse = sparse
        self._index = index
        self._reranker = reranker
        self._redactor = redactor
        self._p = params
        self._reviewed = reviewed

    async def search(
        self, tenant_id: uuid.UUID, query: str, filters: SearchFilters
    ) -> SearchResult:
        with telemetry.search_span() as (span, step):
            step.record(input=lambda: {"query": query})
            result = await self._search(tenant_id, query, filters)
            telemetry.record_hits(step, result)
            span.set_attribute("retrieval.hits", len(result.hits))
            span.set_attribute("retrieval.degraded", ",".join(result.degraded))
            telemetry.HITS.observe(len(result.hits))
            return result

    async def _search(
        self, tenant_id: uuid.UUID, query: str, filters: SearchFilters
    ) -> SearchResult:
        degraded: list[Stage] = []
        with telemetry.stage("encode") as (_, step):
            step.record(input=lambda: {"query": query})
            dense_r, sparse_r = await asyncio.gather(
                self._embedder.embed_query(query),
                self._sparse.encode_query(query),
                return_exceptions=True,
            )
            dense = dense_r if isinstance(dense_r, list) else None
            sparse = sparse_r if isinstance(sparse_r, SparseVector) else None
            step.record(output=lambda: telemetry.encoded_view(dense_r, sparse_r))
        if dense is None:
            self._degrade(degraded, "dense", tenant_id)
        if sparse is None:
            # Local and in-process; dense alone still answers (spec 005 Error handling).
            logger.warning("retrieval sparse encoder failed tenant=%s", tenant_id)
        if dense is None and sparse is None:
            raise SearchUnavailable
        with telemetry.stage("hybrid") as (span, step):
            step.record(
                input=lambda: {
                    "query": query,
                    "filters": filters.model_dump(mode="json"),
                    "prefetch": self._p.prefetch,
                    "candidates": self._p.candidates,
                }
            )
            hits, complete = await self._scoped(tenant_id, dense, sparse, filters)
            step.record(
                output=lambda: {"complete": complete, "hits": telemetry.candidates_view(hits)}
            )
            span.set_attribute("retrieval.candidates", len(hits))
            span.set_attribute("retrieval.departments", len(filters.scope.entries))
        if not complete:
            self._degrade(degraded, "department", tenant_id)
        return await self._finish(tenant_id, query, hits, dense is not None, degraded)

    async def _scoped(
        self,
        tenant_id: uuid.UUID,
        dense: list[float] | None,
        sparse: SparseVector | None,
        filters: SearchFilters,
    ) -> tuple[list[IndexHit], bool]:
        """FR-ACC-11: one hybrid search per scoped department, in parallel, fused by RRF over
        the per-department ranks. A document in several departments appears once. An empty
        scope finds nothing (NFR-ACC-02). The flag is False when a department could not be
        searched and the rest answered; all of them failing raises `SearchUnavailable`."""
        entries = filters.scope.entries
        if not entries:
            return [], True
        results = await asyncio.gather(
            *(
                self._index.hybrid(
                    tenant_id, e, dense, sparse, filters, self._p.prefetch, self._p.candidates
                )
                for e in entries
            ),
            return_exceptions=True,
        )
        lists = [r for r in results if isinstance(r, list)]
        for entry, r in zip(entries, results, strict=True):
            if isinstance(r, SearchUnavailable):
                logger.warning(
                    "retrieval department unavailable department=%s tenant=%s",
                    entry.department_id,
                    tenant_id,
                )
            elif isinstance(r, BaseException):
                raise r
        if not lists:
            raise SearchUnavailable
        # `once`: the same chunk in two departments is one document, not two votes for it.
        hits = lists[0] if len(lists) == 1 else _fuse(lists, self._p.candidates, once=True)
        return hits, len(lists) == len(entries)

    async def search_many(
        self,
        tenant_id: uuid.UUID,
        query: str,
        queries: Sequence[str],
        hyde: Sequence[str],
        filters: SearchFilters,
    ) -> SearchResult:
        """FR-AGL-04: every query (dense + sparse) and every HyDE text (dense only) is searched
        in parallel; candidates are fused by RRF over their per-leg ranks, deduplicated by
        chunk, then reranked once against `query` and diversified by MMR as in `search`."""
        with telemetry.search_span() as (span, step):
            step.record(
                input=lambda: {"query": query, "queries": list(queries), "hyde_count": len(hyde)}
            )
            result = await self._search_many(tenant_id, query, queries, hyde, filters)
            telemetry.record_hits(step, result)
            span.set_attribute("retrieval.hits", len(result.hits))
            span.set_attribute("retrieval.degraded", ",".join(result.degraded))
            telemetry.HITS.observe(len(result.hits))
            return result

    async def _search_many(
        self,
        tenant_id: uuid.UUID,
        query: str,
        queries: Sequence[str],
        hyde: Sequence[str],
        filters: SearchFilters,
    ) -> SearchResult:
        texts = _unique([query, *queries])
        hyde_texts = [h for h in _unique(hyde) if h.lower() not in {t.lower() for t in texts}]
        degraded: list[Stage] = []

        partial = False

        async def leg(text: str, use_sparse: bool) -> tuple[list[IndexHit], bool]:
            nonlocal partial
            dense_r, sparse_r = await asyncio.gather(
                self._embedder.embed_query(text),
                self._sparse.encode_query(text) if use_sparse else _none(),
                return_exceptions=True,
            )
            dense = dense_r if isinstance(dense_r, list) else None
            sparse = sparse_r if isinstance(sparse_r, SparseVector) else None
            if dense is None and sparse is None:
                # The other legs still answer; the trace shows why this one did not.
                raise dense_r if isinstance(dense_r, Exception) else SearchUnavailable()
            hits, complete = await self._scoped(tenant_id, dense, sparse, filters)
            partial = partial or not complete
            return hits, dense is not None

        with telemetry.stage("encode") as (_, step):
            step.record(input=lambda: {"queries": texts, "hyde": hyde_texts})
            results = await asyncio.gather(
                *[leg(t, True) for t in texts],
                *[leg(h, False) for h in hyde_texts],
                return_exceptions=True,
            )
            step.record(
                output=lambda: {
                    "legs": [
                        {
                            "text": text,
                            "error": type(r).__name__ if isinstance(r, BaseException) else None,
                            "hits": telemetry.candidates_view(r[0]) if isinstance(r, tuple) else [],
                        }
                        for text, r in zip([*texts, *hyde_texts], results, strict=True)
                    ]
                }
            )
        legs = [r for r in results if isinstance(r, tuple)]
        if not legs:  # every leg failed to encode or search
            raise SearchUnavailable
        dense_ok = all(ok for _, ok in legs)
        if not dense_ok:
            self._degrade(degraded, "dense", tenant_id)
        if partial:
            self._degrade(degraded, "department", tenant_id)
        hits = _fuse([h for h, _ in legs], self._p.candidates)
        return await self._finish(tenant_id, query, hits, dense_ok, degraded)

    async def _finish(
        self,
        tenant_id: uuid.UUID,
        query: str,
        hits: list[IndexHit],
        dense_ok: bool,
        degraded: list[Stage],
    ) -> SearchResult:
        if not hits:
            return SearchResult(hits=[], degraded=degraded)

        with telemetry.stage("rerank") as (_, step):
            step.record(
                input=lambda: {"query": query, "candidates": telemetry.candidates_view(hits)}
            )
            rerank_scores = await self._rerank(tenant_id, query, hits, degraded, step)
            step.record(output=lambda: _rerank_view(hits, rerank_scores))
        order = list(range(len(hits)))
        if rerank_scores is not None:
            order.sort(key=lambda i: -rerank_scores[i])
        order = _one_per_parent(hits, order)

        vectors = [hits[i].dense for i in order]
        mmr_ranks: dict[int, int] = {}
        # A hit without a dense vector (should not happen with dense up) also means MMR cannot
        # compare it, so it is reported as skipped MMR too.
        if not dense_ok or any(v is None for v in vectors):
            self._degrade(degraded, "mmr", tenant_id)
            final = order[: self._p.final_k]
        else:
            relevance = _normalise(
                [rerank_scores[i] if rerank_scores else hits[i].score for i in order]
            )
            with telemetry.stage("mmr") as (_, step):
                picked = mmr(relevance, vectors, self._p.final_k, self._p.mmr_lambda)  # type: ignore[arg-type]
                ranked = [hits[i] for i in order]
                step.record(
                    input=lambda: {
                        "final_k": self._p.final_k,
                        "lambda": self._p.mmr_lambda,
                        "relevance": relevance,
                        "candidates": telemetry.candidates_view(ranked),
                    },
                    output=lambda: {
                        "picked": telemetry.candidates_view([ranked[j] for j in picked])
                    },
                )
            final = [order[j] for j in picked]
            mmr_ranks = {i: rank for rank, i in enumerate(final, start=1)}

        return SearchResult(
            hits=[
                self._hit(hits[i], rerank_scores[i] if rerank_scores else None, mmr_ranks.get(i))
                for i in final
            ],
            degraded=degraded,
        )

    async def _rerank(
        self,
        tenant_id: uuid.UUID,
        query: str,
        hits: list[IndexHit],
        degraded: list[Stage],
        step: tracing.Step,
    ) -> dict[int, float] | None:
        try:
            # FR-RET-11, FR-PII-29: values nobody approved leave the host as identifiers; fail
            # closed. Chunk text was checked at ingestion, an older title was not.
            kept = await self._kept(tenant_id, hits)
            titles = list(dict.fromkeys(h.chunk.title for h in hits))
            names = [_readable(t) for t in titles]
            redacted, *safe = await identify_others(self._redactor, [query, *names], kept)
            name_of = dict(zip(titles, safe, strict=True))
        except Exception as exc:
            self._degrade(degraded, "rerank", tenant_id, reason="redactor")
            step.update(level="WARNING", status_message=f"redactor: {type(exc).__name__}")
            return None
        try:
            ranked = await self._reranker.rerank(
                # D-0192: a chunk rarely names its own document, so near-twin policies of two
                # companies look the same without the title.
                redacted,
                [f"{name_of[h.chunk.title]}\n{h.chunk.text}" for h in hits],
                top_n=len(hits),
            )
        except RerankUnavailable as exc:
            self._degrade(degraded, "rerank", tenant_id)
            step.update(level="WARNING", status_message=type(exc).__name__)
            return None
        scores = {r.index: r.score for r in ranked}
        # Anything the provider left out ranks last (finite, so MMR can normalise it).
        floor = min(scores.values(), default=0.0) - 1.0
        return {i: scores.get(i, floor) for i in range(len(hits))}

    async def _kept(self, tenant_id: uuid.UUID, hits: list[IndexHit]) -> KeptValues:
        """FR-PII-28: approved here are the candidates of released versions."""
        turn = current()
        kept = KeptValues(turn.identifiers if turn is not None else None)
        if self._reviewed is not None:
            refs = {(h.chunk.document_id, h.chunk.version) for h in hits}
            released = await self._reviewed(tenant_id, sorted(refs))
            for h in hits:
                c = h.chunk
                if (c.document_id, c.version) in released:
                    kept.approve([c.text, _readable(c.title), *c.section])
        return kept

    async def coverage(
        self, tenant_id: uuid.UUID, queries: Sequence[str], texts: Sequence[str]
    ) -> list[float] | None:
        """Best rerank score of `texts` for each query: how well the found passages cover each
        part of a question (agent evidence check, D-0111). None when reranking is unavailable."""
        if not texts:
            return [0.0] * len(queries)
        try:
            # FR-RET-11, FR-PII-28: as in `_rerank`; the turn knows what was approved.
            kept = current() or KeptValues()
            redacted = await identify_others(self._redactor, list(queries), kept)
            ranked = await asyncio.gather(
                *(self._reranker.rerank(q, list(texts), top_n=1) for q in redacted)
            )
        except Exception as exc:  # noqa: BLE001  # caller falls back to the LLM judge
            logger.warning("coverage check unavailable error=%s", type(exc).__name__)
            return None
        return [max((r.score for r in rs), default=0.0) for rs in ranked]

    @staticmethod
    def _degrade(
        degraded: list[Stage], stage: Stage, tenant_id: uuid.UUID, reason: str = "unavailable"
    ) -> None:
        degraded.append(stage)
        telemetry.DEGRADED.labels(stage).inc()
        logger.warning("retrieval degraded stage=%s reason=%s tenant=%s", stage, reason, tenant_id)

    @staticmethod
    def _hit(h: IndexHit, rerank: float | None, mmr_rank: int | None) -> Hit:
        c = h.chunk
        return Hit(
            text=c.parent_text or c.text,
            citation=Citation(
                document_id=c.document_id,
                department_id=h.department_id,
                title=c.title,
                filename=c.filename,
                version=c.version,
                section=c.section,
                page_start=c.page_start,
                page_end=c.page_end,
            ),
            scores=StageScores(rrf=h.score, rerank=rerank, mmr_rank=mmr_rank),
        )


RRF_K = 60  # standard RRF constant, as Qdrant uses (ADR-0008)


def _readable(title: str) -> str:
    """`UCO_Claim_Policy.pdf` -> `UCO Claim Policy`."""
    return re.sub(r"\.[A-Za-z][A-Za-z0-9]{1,4}$", "", title).replace("_", " ").strip()


def _unique(texts: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for t in texts:
        key = " ".join(t.split()).lower()
        if key and key not in seen:
            seen.add(key)
            out.append(t.strip())
    return out


async def _none() -> None:
    return None


def _fuse(lists: Sequence[list[IndexHit]], limit: int, once: bool = False) -> list[IndexHit]:
    """RRF over per-leg ranks, one entry per chunk; keeps the copy that has a dense vector.
    `once`: a chunk found in several lists scores by its best rank, not the sum."""
    scores: dict[tuple[uuid.UUID, int, int], float] = {}
    best: dict[tuple[uuid.UUID, int, int], IndexHit] = {}
    for hits in lists:
        for rank, h in enumerate(hits, start=1):
            key = (h.chunk.document_id, h.chunk.version, h.chunk.chunk_index)
            score = 1.0 / (RRF_K + rank)
            scores[key] = max(scores.get(key, 0.0), score) if once else scores.get(key, 0.0) + score
            if key not in best or (best[key].dense is None and h.dense is not None):
                best[key] = h
    order = sorted(scores, key=lambda k: -scores[k])[:limit]
    return [best[k].model_copy(update={"score": scores[k]}) for k in order]


def _one_per_parent(hits: list[IndexHit], order: list[int]) -> list[int]:
    """FR-TSQ-14: children of one parent give the same text, so only the best-ranked stays."""
    seen: set[tuple[uuid.UUID, uuid.UUID, int]] = set()
    out: list[int] = []
    for i in order:
        c = hits[i].chunk
        if c.parent_index is not None:
            key = (c.document_id, c.version_id, c.parent_index)
            if key in seen:
                continue
            seen.add(key)
        out.append(i)
    return out


def _rerank_view(hits: list[IndexHit], scores: dict[int, float] | None) -> dict[str, object]:
    """Content mode only (D-0149): how rerank reordered the fused candidates."""
    if scores is None:
        return {"candidates": len(hits), "reranked": False}
    order = sorted(range(len(hits)), key=lambda i: -scores[i])
    return {
        "candidates": len(hits),
        "reranked": True,
        "top": [
            {"rrf_rank": i + 1, "rerank": scores[i], "document": hits[i].chunk.title}
            for i in order[:10]
        ],
    }
