"""Guardrail telemetry (NFR-GRD-03): checks by rail and verdict, check latency by rail, and a
Langfuse span per rail. The span's verdict metadata, like all span content, is sent only with
the dev-only content flag (D-0094); without it the span carries its name and timing."""

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from prometheus_client import Counter, Histogram

from app.core import tracing
from app.core.metrics import REGISTRY

# Verdict labels: pass, block, drop, error (BR-GRD-01: an error is counted even when it blocks),
# cancelled (an injection block or a client disconnect stopped the check).
CHECKS = Counter(
    "guardrail_checks_total",
    "Guardrail checks by rail and verdict.",
    ["rail", "verdict"],
    registry=REGISTRY,
)
# Buckets around the 300 ms input budget (NFR-GRD-01).
CHECK_SECONDS = Histogram(
    "guardrail_check_seconds",
    "Guardrail check latency by rail.",
    ["rail"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0),
    registry=REGISTRY,
)


@dataclass
class Check:
    verdict: str = "error"  # set by the caller; an exception leaves "error"


@contextmanager
def measure(rail: str) -> Iterator[Check]:
    check = Check()
    start = time.perf_counter()
    with tracing.step(f"guardrail.{rail}") as span:
        try:
            yield check
        except asyncio.CancelledError:
            check.verdict = "cancelled"
            raise
        finally:
            CHECK_SECONDS.labels(rail).observe(time.perf_counter() - start)
            CHECKS.labels(rail, check.verdict).inc()
            span.update(metadata={"verdict": check.verdict})


def count(rail: str, verdict: str, n: int = 1) -> None:
    if n:
        CHECKS.labels(rail, verdict).inc(n)
