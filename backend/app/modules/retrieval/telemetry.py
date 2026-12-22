"""Retrieval telemetry (NFR-RET-02): one OTel span and one histogram sample per stage, a total
search histogram, degraded and hit-count series. Labels are stage names only (bounded); span
attributes are counts and stage names, never query or chunk text (NFR-RET-04); the Langfuse
step carries the query and hits only in content mode (FR-TRC-01, D-0149). Search latency and
hit count are observed for completed searches only; 503s show in the HTTP error-rate series."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace
from prometheus_client import Counter, Histogram

from app.core import tracing
from app.core.metrics import REGISTRY
from app.modules.retrieval.schemas import Hit, SearchResult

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
        _tracer.start_as_current_span(f"retrieval.{name}") as span,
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
        _tracer.start_as_current_span("retrieval.search") as span,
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


def record_search(step: tracing.Step, query: str, result: SearchResult, **extra: object) -> None:
    """Content mode only (FR-TRC-01): the query and the final hits, built lazily."""
    step.record(
        input=lambda: {"query": query, **extra},
        output=lambda: {
            "degraded": list(result.degraded),
            "hits": [hit_view(h) for h in result.hits],
        },
    )
