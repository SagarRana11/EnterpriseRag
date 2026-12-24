"""Agent telemetry (NFR-AGT-01, NFR-AGT-02): first-token and total turn latency histograms and
a turn counter by intent and outcome, all labelled by level `l1`/`l2`, and a histogram of
L2 retry loops (NFR-AGL-02; bounded labels). One OTel span per turn with enums and
counts only; the Langfuse turn trace carries prompts, answer and citations only with the
dev-only content flag (FR-TRC-01, D-0101: citations are for development observability)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from opentelemetry import trace
from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY
from app.core.telemetry import quiet_span

# Buckets around the targets: first token < 3 s, full answer < 15 s (NFR-AGT-01).
_BUCKETS = (0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, 60.0)

FIRST_TOKEN_SECONDS = Histogram(
    "agent_first_token_seconds",
    "Time from turn start to the first streamed answer token.",
    ["intent", "level"],
    buckets=_BUCKETS,
    registry=REGISTRY,
)
TURN_SECONDS = Histogram(
    "agent_turn_duration_seconds",
    "End-to-end agent turn latency.",
    ["intent", "level"],
    buckets=_BUCKETS,
    registry=REGISTRY,
)
TURNS = Counter(
    "agent_turns_total",
    "Agent turns by intent and outcome.",
    ["intent", "outcome", "level"],
    registry=REGISTRY,
)
# BR-AGL-01 caps retries at 2, so integer buckets cover every value.
L2_RETRY_LOOPS = Histogram(
    "agent_l2_retry_loops",
    "Retry loops per L2 turn.",
    buckets=(0, 1, 2),
    registry=REGISTRY,
)

_tracer = trace.get_tracer("app.modules.agent")


@dataclass
class TurnClock:
    start: float = field(default_factory=time.perf_counter)
    first_token: float | None = None

    def token(self) -> None:
        if self.first_token is None:
            self.first_token = time.perf_counter() - self.start

    def finish(self, intent: str, outcome: str | None, level: str = "l1", loops: int = 0) -> float:
        total = time.perf_counter() - self.start
        if self.first_token is not None:
            FIRST_TOKEN_SECONDS.labels(intent, level).observe(self.first_token)
        TURN_SECONDS.labels(intent, level).observe(total)
        TURNS.labels(intent, outcome or "none", level).inc()
        if level == "l2":
            L2_RETRY_LOOPS.observe(loops)
        return total


@contextmanager
def turn_span() -> Iterator[trace.Span]:
    with quiet_span(_tracer, "agent.turn") as span:
        yield span
