"""Agent telemetry (NFR-AGT-01, NFR-AGT-02): first-token and total turn latency histograms and
a turn counter by intent and outcome (bounded labels). One OTel span per turn with enums and
counts only; the Langfuse turn trace carries prompts, answer and citations only with the
dev-only content flag (FR-TRC-01, D-0101: citations are for development observability)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from opentelemetry import trace
from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY

# Buckets around the targets: first token < 3 s, full answer < 15 s (NFR-AGT-01).
_BUCKETS = (0.25, 0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 7.5, 10.0, 15.0, 20.0, 30.0, 60.0)

FIRST_TOKEN_SECONDS = Histogram(
    "agent_first_token_seconds",
    "Time from turn start to the first streamed answer token.",
    ["intent"],
    buckets=_BUCKETS,
    registry=REGISTRY,
)
TURN_SECONDS = Histogram(
    "agent_turn_duration_seconds",
    "End-to-end agent turn latency.",
    ["intent"],
    buckets=_BUCKETS,
    registry=REGISTRY,
)
TURNS = Counter(
    "agent_turns_total",
    "Agent turns by intent and outcome.",
    ["intent", "outcome"],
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

    def finish(self, intent: str, outcome: str | None) -> float:
        total = time.perf_counter() - self.start
        if self.first_token is not None:
            FIRST_TOKEN_SECONDS.labels(intent).observe(self.first_token)
        TURN_SECONDS.labels(intent).observe(total)
        TURNS.labels(intent, outcome or "none").inc()
        return total


@contextmanager
def turn_span() -> Iterator[trace.Span]:
    with _tracer.start_as_current_span("agent.turn") as span:
        yield span
