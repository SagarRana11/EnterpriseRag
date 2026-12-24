"""GraphRAG telemetry (NFR-GRF-02, NFR-GRF-04); labels are fixed names only."""

from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY

QUESTIONS = Counter(
    "graph_questions_total",
    "Graph questions by outcome.",
    ["outcome"],  # answered, off, no_entity, no_passage, failed
    registry=REGISTRY,
)
QUESTION_SECONDS = Histogram(
    "graph_question_duration_seconds",
    "Graph question latency.",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0),
    registry=REGISTRY,
)
CHUNKS = Counter(
    "graph_chunks_total",
    "Chunks sent to the extraction LLM by outcome.",
    ["outcome"],  # extracted, bad_output
    registry=REGISTRY,
)
CHUNK_SECONDS = Histogram(
    "graph_chunk_extract_seconds",
    "Extraction time per chunk.",
    buckets=(1, 2, 5, 10, 20, 30, 60, 120),
    registry=REGISTRY,
)
