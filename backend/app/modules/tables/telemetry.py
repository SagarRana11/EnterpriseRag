"""Tables telemetry (NFR-TSQ-02): outcome counts and latency; labels are fixed names only."""

from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY

QUESTIONS = Counter(
    "tables_questions_total",
    "Table questions by outcome.",
    ["outcome"],  # answered, no_candidates, no_table, rejected, stale, failed
    registry=REGISTRY,
)
QUESTION_SECONDS = Histogram(
    "tables_question_duration_seconds",
    "Table question latency, plan call included.",
    buckets=(0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 20.0, 60.0),
    registry=REGISTRY,
)
