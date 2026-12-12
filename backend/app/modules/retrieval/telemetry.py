"""Retrieval telemetry (NFR-RET-02): one OTel span and one histogram sample per stage, a total
search histogram, degraded and hit-count series. Labels are stage names only (bounded); span
attributes are counts and stage names, never query or chunk text (NFR-RET-04). Search latency and
hit count are observed for completed searches only; 503s show in the HTTP error-rate series."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from opentelemetry import trace
from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY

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
def stage(name: str) -> Iterator[trace.Span]:
    start = time.perf_counter()
    with _tracer.start_as_current_span(f"retrieval.{name}") as span:
        try:
            yield span
        finally:
            STAGE_SECONDS.labels(name).observe(time.perf_counter() - start)


@contextmanager
def search_span() -> Iterator[trace.Span]:
    start = time.perf_counter()
    with _tracer.start_as_current_span("retrieval.search") as span:
        try:
            yield span
        finally:
            SEARCH_SECONDS.observe(time.perf_counter() - start)
