"""Retrieval telemetry (NFR-RET-02): one OTel span and one histogram sample per stage, a total
search histogram, degraded and hit-count series. Labels are stage names only (bounded); span
attributes are counts and stage names, never query or chunk text (NFR-RET-04); the Langfuse
step carries the query and hits only in content mode (FR-TRC-01, D-0149). Search latency and
hit count are observed for completed searches only; 503s show in the HTTP error-rate series."""

import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

from opentelemetry import trace
from prometheus_client import Counter, Histogram

from app.core import tracing
from app.core.ai.sparse import SparseVector
from app.core.metrics import REGISTRY
from app.core.telemetry import quiet_span
from app.modules.retrieval.schemas import Hit, IndexHit, SearchResult

# Buckets around the 1 s p95 target (NFR-RET-01).
_BUCKETS = (0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0)

SEARCH_SECONDS = Histogram(
    "retrieval_search_duration_seconds",
    "End-to-end retrieval search latency.",
    buckets=_BUCKETS,
    registry=REGISTRY,
)
STAGE_SECONDS = Histogram(
    "retrieval_stage_duration_seconds",
    "Retrieval latency per stage.",
    ["stage"],
    buckets=_BUCKETS,
    registry=REGISTRY,
)
DEGRADED = Counter(
    "retrieval_degraded_total",
    "Searches that skipped a stage.",
    ["stage"],
    registry=REGISTRY,
)
HITS = Histogram(
    "retrieval_hits",
    "Hits returned per search.",
    buckets=(0, 1, 2, 4, 8, 16),
    registry=REGISTRY,
)

_tracer = trace.get_tracer("app.modules.retrieval")


@contextmanager
def stage(name: str) -> Iterator[tuple[trace.Span, tracing.Step]]:
    start = time.perf_counter()
    # D-0148: the same stage as a Langfuse span, so rerank and search timings show per trace.
    with (
        quiet_span(_tracer, f"retrieval.{name}") as span,
        tracing.step(f"retrieval.{name}") as step,
    ):
        try:
            yield span, step
        finally:
            STAGE_SECONDS.labels(name).observe(time.perf_counter() - start)


@contextmanager
def search_span() -> Iterator[tuple[trace.Span, tracing.Step]]:
    start = time.perf_counter()
    with (
        quiet_span(_tracer, "retrieval.search") as span,
        tracing.step("retrieval.search") as step,
    ):
        try:
            yield span, step
        finally:
            SEARCH_SECONDS.observe(time.perf_counter() - start)


SNIPPET_CHARS = 300  # enough to judge a hit in Langfuse without copying whole chunks


def hit_view(h: Hit) -> dict[str, object]:
    c = h.citation
    return {
        "document": c.title or c.filename,
        "version": c.version,
        "section": " > ".join(c.section),
        "pages": [c.page_start, c.page_end],
        "rrf": h.scores.rrf,
        "rerank": h.scores.rerank,
        "mmr_rank": h.scores.mmr_rank,
        "snippet": h.text[:SNIPPET_CHARS],
    }


def candidates_view(hits: Sequence[IndexHit]) -> list[dict[str, object]]:
    """Candidates before the final hits are built, in their current order (FR-TRC-09)."""
    return [
        {
            "rank": n,
            "document": h.chunk.title or h.chunk.filename,
            "section": " > ".join(h.chunk.section),
            "score": h.score,
            "snippet": h.chunk.text[:SNIPPET_CHARS],
        }
        for n, h in enumerate(hits, start=1)
    ]


def encoded_view(dense: object, sparse: object) -> dict[str, object]:
    """Vector sizes, or the error type of an encoder that failed."""

    def view(v: object) -> object:
        match v:
            case BaseException():
                return {"error": type(v).__name__}
            case SparseVector():
                return {"non_zero": len(v.indices)}
            case list():
                return {"dim": len(v), "head": v[:8]}
        return None

    return {"dense": view(dense), "sparse": view(sparse)}


def record_hits(step: tracing.Step, result: SearchResult) -> None:
    """Content mode only (FR-TRC-01): the final hits, built lazily."""
    step.record(
        output=lambda: {
            "degraded": list(result.degraded),
            "hits": [hit_view(h) for h in result.hits],
        },
    )
